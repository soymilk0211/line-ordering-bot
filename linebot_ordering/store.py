"""儲存層：OrderStore 介面 + SQLite 實作（預設）+ orders.csv 匯出。

要換成 Google Sheets：照 OrderStore 的方法簽章另寫一個類別即可（見 README「換儲存層」）。
重點契約：create_order 必須原子地配發訂單編號；set_status 必須是 compare-and-set。
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

EVENT_TTL = timedelta(days=7)  # 去重紀錄保留天數（LINE 重送期遠短於此）

STATUS_LABEL = {"pending": "待處理", "preparing": "製作中", "ready": "可取餐", "done": "已完成", "cancelled": "已取消"}
# 狀態機：只允許這些轉換；done / cancelled 為終態
TRANSITIONS = {
    "pending": {"preparing", "cancelled"},
    "preparing": {"ready", "cancelled"},
    "ready": {"done", "cancelled"},
    "done": set(),
    "cancelled": set(),
}
ACTIVE = ("pending", "preparing", "ready")


class OrderStore(Protocol):
    def get_session(self, user_id: str) -> dict: ...
    def save_session(self, user_id: str, session: dict, now: datetime) -> None: ...
    def claim_event(self, event_id: str, now: datetime) -> bool: ...  # 第一次看到回 True（冪等去重）
    def release_event(self, event_id: str) -> None: ...
    def create_order(self, user_id: str, lines: list[dict], total: int, pickup_at: str,
                     note: str, now: datetime) -> dict: ...
    def get_order(self, order_no: str) -> dict | None: ...
    def set_status(self, order_no: str, expected: str, new: str, now: datetime) -> bool: ...
    def list_orders(self, statuses: tuple[str, ...] = ACTIVE, user_id: str | None = None,
                    limit: int = 20) -> list[dict]: ...


SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(user_id TEXT PRIMARY KEY, data TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(event_id TEXT PRIMARY KEY, seen_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seq(day TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS orders(
  order_no TEXT PRIMARY KEY, user_id TEXT NOT NULL, items TEXT NOT NULL, total INTEGER NOT NULL,
  pickup_at TEXT NOT NULL, note TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id, created_at);
"""


class SQLiteStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        if self.path != ":memory:":
            os.chmod(self.path, 0o600)  # 內含 LINE userId／訂單／備註，只給擁有者讀寫

    def _tx(self, sql_fn):
        # shortcut: 單一連線 + 行程內鎖，適合單機小店；多行程/多實例請換 Postgres 或 Sheets 實作
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                out = sql_fn(self._conn)
                self._conn.execute("COMMIT")
                return out
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def get_session(self, user_id):
        with self._lock:
            r = self._conn.execute("SELECT data FROM sessions WHERE user_id=?", (user_id,)).fetchone()
        return json.loads(r["data"]) if r else {}

    def save_session(self, user_id, session, now):
        self._tx(lambda c: c.execute(
            "INSERT INTO sessions VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
            (user_id, json.dumps(session, ensure_ascii=False), now.isoformat())))

    def claim_event(self, event_id, now):
        def run(c):
            c.execute("DELETE FROM events WHERE seen_at < ?", ((now - EVENT_TTL).isoformat(),))  # 清掉過期去重紀錄
            return c.execute("INSERT OR IGNORE INTO events VALUES(?,?)", (event_id, now.isoformat())).rowcount == 1
        return self._tx(run)

    def release_event(self, event_id):
        self._tx(lambda c: c.execute("DELETE FROM events WHERE event_id=?", (event_id,)))

    def create_order(self, user_id, lines, total, pickup_at, note, now):
        day = now.strftime("%y%m%d")

        def run(c):
            c.execute("INSERT INTO seq VALUES(?,1) ON CONFLICT(day) DO UPDATE SET n=n+1", (day,))
            n = c.execute("SELECT n FROM seq WHERE day=?", (day,)).fetchone()["n"]
            no = f"{day}-{n:03d}"  # 訂單編號：YYMMDD-當日流水號
            c.execute("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?)",
                      (no, user_id, json.dumps(lines, ensure_ascii=False), total, pickup_at, note,
                       "pending", now.isoformat(), now.isoformat()))
            return no
        return self.get_order(self._tx(run))  # type: ignore[return-value]

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        d["items"] = json.loads(d["items"])
        return d

    def get_order(self, order_no):
        with self._lock:
            r = self._conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
        return self._row(r) if r else None

    def set_status(self, order_no, expected, new, now):
        if new not in TRANSITIONS.get(expected, ()):
            return False
        return self._tx(lambda c: c.execute(
            "UPDATE orders SET status=?, updated_at=? WHERE order_no=? AND status=?",
            (new, now.isoformat(), order_no, expected)).rowcount == 1)

    def list_orders(self, statuses=ACTIVE, user_id=None, limit=20):
        q = f"SELECT * FROM orders WHERE status IN ({','.join('?' * len(statuses))})"
        args: list = list(statuses)
        if user_id:
            q += " AND user_id=?"
            args.append(user_id)
        with self._lock:
            rows = self._conn.execute(q + " ORDER BY created_at DESC, order_no DESC LIMIT ?", (*args, limit)).fetchall()
        return [self._row(r) for r in rows]


# --- 與 shop-agent 的 orders.csv 欄位相容的匯出 ---
SHOP_AGENT_COLUMNS = ["order_id", "customer_name", "phone_last4", "items", "total", "paid", "status",
                      "shipped_at", "carrier", "tracking_no", "updated_at"]


def items_text(items: list[dict]) -> str:
    return "；".join(f"{i['name']}{'（' + i['spec'] + '）' if i['spec'] else ''}×{i['qty']}" for i in items)


def export_orders_csv(orders: list[dict]) -> str:
    """欄位同 shop-agent 的 orders.csv；status 填本模組的中文狀態（待處理/製作中/可取餐/已完成/已取消），
    不含物流欄位（留空）。customer_name 固定「LINE 顧客」（本模組不抓顯示名稱、不蒐集電話）。"""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(SHOP_AGENT_COLUMNS)
    for o in orders:
        w.writerow([o["order_no"], "LINE 顧客", "", items_text(o["items"]), o["total"], "否",
                    STATUS_LABEL[o["status"]], "", "", "", o["updated_at"]])
    return out.getvalue()
