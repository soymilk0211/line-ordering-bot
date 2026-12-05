"""點餐流程：看菜單 → 選規格 → 購物車 → 取餐時間/備註 → 送出 → 店員改狀態 → 通知客人。

handle(user_id, kind, data) 回傳要 reply 給該使用者的訊息；通知（push）由 line 物件送出。
所有金額都在伺服器端用 Menu.price_cart 重算，客戶端 postback 裡的數字只拿來比對、不拿來計價。
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import parse_qs

from . import flex as fx
from .config import now_taipei, staff_ids
from .menu import MAX_LINES, MAX_QTY, Menu, MenuError
from .store import ACTIVE, STATUS_LABEL, TRANSITIONS, OrderStore

log = logging.getLogger("linebot_ordering.flow")

NOTE_MAX = 100
STAFF_CMD = re.compile(r"^(製作中|可取餐|完成|取消)\s*#?\s*([0-9\-]{1,10})$")
STAFF_VERB = {"製作中": "preparing", "可取餐": "ready", "完成": "done", "取消": "cancelled"}
CUSTOMER_MSG = {
    "preparing": "開始製作了，請稍候。",
    "ready": "可以取餐了！",
    "done": "已完成，謝謝光臨！",
    "cancelled": "已被店家取消，如有疑問請洽店家。",
}
HELP = "可用指令：\n・菜單（開始點餐）\n・購物車\n・我的訂單\n・清空購物車"
LABEL = {"size": "尺寸", "sugar": "甜度", "ice": "冰塊"}
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_note(s: str) -> str:
    return _CTRL.sub("", s).strip()[:NOTE_MAX]


class Flow:
    def __init__(self, menu: Menu, store: OrderStore, line, staff: Callable[[], frozenset[str]] | frozenset[str] = staff_ids,
                 clock: Callable[[], datetime] = now_taipei):
        self.menu, self.store, self.line, self.clock = menu, store, line, clock
        self._staff = staff if callable(staff) else (lambda: staff)
        # shortcut: 行程內單一鎖，保證同一使用者的 讀-改-寫 不交錯；多實例部署需改成資料庫層的樂觀鎖
        self._lock = threading.Lock()

    def is_staff(self, uid: str) -> bool:
        return uid in self._staff()

    # ------------------------------------------------------------ 入口
    def handle(self, uid: str, kind: str, data: str) -> list[dict]:
        with self._lock:
            session = self.store.get_session(uid)
            try:
                msgs = self._postback(uid, session, data) if kind == "postback" else self._text(uid, session, data)
            except MenuError as e:
                msgs = [fx.text(f"⚠️ {e}")]
            self.store.save_session(uid, session, self.clock())
            return msgs

    # ------------------------------------------------------------ 文字
    def _text(self, uid, s, raw: str) -> list[dict]:
        t = raw.strip()
        m = STAFF_CMD.match(t)
        if m:
            return self._staff_status(uid, self._order_no(m.group(2)), STAFF_VERB[m.group(1)])
        if t in ("待處理", "待處理訂單"):
            return self._staff_list(uid)
        if t in ("菜單", "點餐", "menu"):
            s["stage"] = None
            return self._show_menu()
        if t == "購物車":
            return self._show_cart(s)
        if t == "清空購物車":
            s.clear()
            return [fx.text("購物車已清空。")]
        if t == "我的訂單":
            return self._my_orders(uid)
        if s.get("stage") == "pickup":
            return self._set_pickup(s, t)
        if s.get("stage") == "note":
            return self._set_note(s, clean_note(raw))
        return [fx.text(HELP, [("看菜單", fx.pb(a="menu")), ("購物車", fx.pb(a="cart"))])]

    # ------------------------------------------------------------ postback
    def _postback(self, uid, s, data: str) -> list[dict]:
        q = {k: v[0] for k, v in parse_qs(data, max_num_fields=10).items()}
        a = q.get("a", "")
        if a == "menu":
            s["stage"] = None
            return self._show_menu()
        if a == "cat":
            c = fx.item_carousel(self.menu, self._int(q.get("c")))
            return [c] if c else [fx.text("找不到這個分類。")]
        if a == "cart":
            s["stage"] = None
            return self._show_cart(s)
        if a == "clear":
            s.clear()
            return [fx.text("購物車已清空。")]
        if a == "pick":
            return self._start_draft(s, q.get("i", ""))
        if a in ("set", "tp", "tpdone", "qty"):
            return self._draft_step(s, a, q)
        if a in ("inc", "dec", "del"):
            return self._edit_line(s, a, self._int(q.get("n")))
        if a == "checkout":
            return self._checkout(s)
        if a == "pk":
            return self._set_pickup(s, "asap") if q.get("v") == "asap" else [fx.text("請輸入取餐時間，例如 15:30")]
        if a == "nonote":
            return self._set_note(s, "")
        if a == "confirm":
            return self._confirm(uid, s, self._int(q.get("t")))
        if a == "mine":
            return self._my_orders(uid)
        if a == "ccancel":
            return self._customer_cancel(uid, q.get("o", ""))
        if a == "st":
            return self._staff_status(uid, q.get("o", ""), q.get("s", ""))
        return [fx.text(HELP)]

    @staticmethod
    def _int(v) -> int:
        try:
            return int(v)
        except (TypeError, ValueError):
            return -1

    # ------------------------------------------------------------ 菜單 / 規格
    def _show_menu(self) -> list[dict]:
        head = f"{self.menu.shop_name}\n營業時間 {self.menu.hours_text()}"
        if not self.menu.accepting_orders(self.clock()):
            head += "\n（目前不在接單時間，可先瀏覽菜單）"
        return [fx.text(head), fx.category_carousel(self.menu)]

    def _start_draft(self, s, item_id: str) -> list[dict]:
        it = self.menu.item(item_id)
        if not it:
            return [fx.text("找不到這個品項。")]
        if it.get("available", True) is False:
            return [fx.text(f"{it['name']} 目前已售完。")]
        if len(s.get("cart", [])) >= MAX_LINES:
            return [fx.text(f"購物車最多 {MAX_LINES} 種品項，請先結帳或刪除。")]
        s["draft"] = {"item_id": item_id, "toppings": [], "tp_done": False}
        return self._ask(s)

    def _ask(self, s) -> list[dict]:
        d = s["draft"]
        it = self.menu.item(d["item_id"])
        opts = it.get("options", [])
        for key in ("size", "sugar", "ice"):
            if key in opts and not d.get(key):
                q = [(c["name"] + (f" +{fx.money(c['delta'])}" if c.get("delta") else ""), fx.pb(a="set", k=key, v=c["id"]))
                     for c in self.menu.choices(key)]
                return [fx.text(f"{it['name']}：請選擇{LABEL[key]}", q)]
        if "toppings" in opts and not d["tp_done"]:
            q = [(("✓" if c["id"] in d["toppings"] else "") + f"{c['name']} +{fx.money(c['price'])}", fx.pb(a="tp", v=c["id"]))
                 for c in self.menu.choices("toppings")]
            q.append(("完成／不加料", fx.pb(a="tpdone")))
            return [fx.text(f"{it['name']}：要加料嗎？（可多選，點一次加入、再點取消）", q)]
        return [fx.text(f"{it['name']}：要幾份？", [(str(n), fx.pb(a="qty", v=n)) for n in range(1, 6)])]

    def _draft_step(self, s, a, q) -> list[dict]:
        d = s.get("draft")
        if not d:
            return [fx.text("這個選項已過期，請重新點選品項。", [("看菜單", fx.pb(a="menu"))])]
        opts = self.menu.item(d["item_id"]).get("options", [])
        if a == "set":
            k = q.get("k", "")
            if k not in LABEL or k not in opts or not self.menu.choice(k, q.get("v", "")):
                return [fx.text("無效的選項。")]
            d[k] = q["v"]
        elif a == "tp":
            if "toppings" not in opts or not self.menu.choice("toppings", q.get("v", "")):
                return [fx.text("無效的加料。")]
            d["toppings"] = sorted(set(d["toppings"]) ^ {q["v"]})
        elif a == "tpdone":
            d["tp_done"] = True
        else:  # qty
            qty = self._int(q.get("v"))
            if not 1 <= qty <= MAX_QTY:
                return [fx.text("數量不正確。")]
            return self._commit_draft(s, {**d, "qty": qty})
        return self._ask(s)

    def _commit_draft(self, s, line) -> list[dict]:
        line = {k: line.get(k) for k in ("item_id", "size", "sugar", "ice", "toppings", "qty")}
        self.menu.price_line(line)  # 驗證（不合法會丟 MenuError）
        cart = s.setdefault("cart", [])
        same = next((l for l in cart if {k: v for k, v in l.items() if k != "qty"} == {k: v for k, v in line.items() if k != "qty"}), None)
        if same:
            if same["qty"] + line["qty"] > MAX_QTY:
                raise MenuError(f"同一品項最多 {MAX_QTY} 份")
            same["qty"] += line["qty"]
        else:
            cart.append(line)
        s["draft"] = None
        return [fx.text("已加入購物車 ✅")] + self._show_cart(s)

    # ------------------------------------------------------------ 購物車
    def _priced(self, s) -> tuple[list[dict], int]:
        """重算價格；菜單改版導致失效的品項會被移出購物車。"""
        good, priced = [], []
        for l in s.get("cart", []):
            try:
                priced.append(self.menu.price_line(l))
                good.append(l)
            except MenuError:
                pass
        s["cart"] = good
        return priced, sum(p["total"] for p in priced)

    def _show_cart(self, s) -> list[dict]:
        priced, total = self._priced(s)
        if not priced:
            return [fx.text("購物車是空的。", [("看菜單", fx.pb(a="menu"))])]
        return [fx.cart_flex(priced, total)]

    def _edit_line(self, s, a, n) -> list[dict]:
        cart = s.get("cart", [])
        if not 0 <= n < len(cart):
            return self._show_cart(s)
        if a == "del" or (a == "dec" and cart[n]["qty"] <= 1):
            cart.pop(n)
        else:
            cart[n]["qty"] = min(MAX_QTY, cart[n]["qty"] + (1 if a == "inc" else -1))
        s["stage"] = None
        return self._show_cart(s)

    # ------------------------------------------------------------ 結帳
    def _closed_msg(self) -> list[dict]:
        return [fx.text(f"目前不在接單時間（營業時間 {self.menu.hours_text()}），請於營業時間內再下單。")]

    def _checkout(self, s) -> list[dict]:
        priced, _ = self._priced(s)
        if not priced:
            return self._show_cart(s)
        if not self.menu.accepting_orders(self.clock()):
            return self._closed_msg()
        s["stage"] = "pickup"
        s.pop("pickup", None)
        return [fx.text("請輸入取餐時間（24 小時制，例如 15:30），或按「盡快」。\n"
                        f"最快約 {self.menu.prep_minutes()} 分鐘後，僅限今日。", [("盡快", fx.pb(a="pk", v="asap"))])]

    def _set_pickup(self, s, t: str) -> list[dict]:
        if s.get("stage") != "pickup":
            return [fx.text("請先從購物車按「結帳」。", [("購物車", fx.pb(a="cart"))])]
        now = self.clock()
        if not self.menu.accepting_orders(now):
            return self._closed_msg()
        if t == "asap":
            pickup = (now + timedelta(minutes=self.menu.prep_minutes())).replace(second=0, microsecond=0) + timedelta(minutes=1)
        else:
            m = re.fullmatch(r"(\d{1,2})[:：]?(\d{2})", t)
            if not m or int(m[1]) > 23 or int(m[2]) > 59:
                return [fx.text("時間格式不正確，請輸入 24 小時制，例如 15:30。", [("盡快", fx.pb(a="pk", v="asap"))])]
            pickup = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
        err = self.menu.pickup_valid(now, pickup)
        if err:
            return [fx.text(f"{err}，請重新輸入。", [("盡快", fx.pb(a="pk", v="asap"))])]
        s["pickup"], s["stage"] = pickup.isoformat(), "note"
        return [fx.text(f"取餐時間 {pickup:%H:%M}。有什麼備註嗎？（最多 {NOTE_MAX} 字）", [("無備註", fx.pb(a="nonote"))])]

    def _set_note(self, s, note: str) -> list[dict]:
        if s.get("stage") != "note":
            return [fx.text("請先從購物車按「結帳」。", [("購物車", fx.pb(a="cart"))])]
        priced, total = self._priced(s)
        if not priced:
            return self._show_cart(s)
        s["note"], s["stage"] = note, "confirm"
        return [fx.confirm_flex(priced, total, s["pickup"][11:16], note)]

    def _confirm(self, uid, s, client_total: int) -> list[dict]:
        if s.get("stage") != "confirm" or not s.get("cart"):
            return [fx.text("沒有待確認的訂單（可能已送出）。查詢請輸入「我的訂單」。", [("我的訂單", fx.pb(a="mine"))])]
        now = self.clock()
        if not self.menu.accepting_orders(now):
            return self._closed_msg()
        err = self.menu.pickup_valid(now, datetime.fromisoformat(s["pickup"]))
        if err:
            s["stage"] = "pickup"
            return [fx.text(f"{err}，請重新輸入取餐時間。", [("盡快", fx.pb(a="pk", v="asap"))])]
        priced, total = self.menu.price_cart(s["cart"])  # 伺服器端重算
        if client_total != total:  # 按鈕上的金額與現在不符（菜單異動/舊訊息）→ 要求重新確認
            return [fx.text("金額有變動，請重新確認。"), fx.confirm_flex(priced, total, s["pickup"][11:16], s.get("note", ""))]
        order = self.store.create_order(uid, priced, total, s["pickup"], s.get("note", ""), now)
        s.clear()  # 清購物車 → 重複按「確認送出」只會看到「沒有待確認的訂單」
        self._notify_staff(order)
        return [fx.text(f"✅ 訂單已送出！編號 {order['order_no']}，店家確認後會通知你。"), fx.customer_order_flex(order)]

    def _notify_staff(self, order: dict) -> None:
        for sid in self._staff():
            if not self.line.push(sid, [fx.text(f"🔔 新訂單 {order['order_no']}"), fx.staff_order_flex(order)]):
                log.warning("通知店員失敗（訂單 %s 已建立）", order["order_no"])

    # ------------------------------------------------------------ 訂單查詢 / 取消
    def _my_orders(self, uid) -> list[dict]:
        rows = self.store.list_orders(ACTIVE + ("done", "cancelled"), user_id=uid, limit=3)
        return [fx.customer_order_flex(o) for o in rows] or [fx.text("目前沒有訂單。")]

    def _customer_cancel(self, uid, order_no) -> list[dict]:
        o = self.store.get_order(order_no)
        if not o or o["user_id"] != uid:
            return [fx.text("找不到這筆訂單。")]
        if not self.store.set_status(order_no, "pending", "cancelled", self.clock()):
            return [fx.text(f"訂單 {order_no} 已是「{STATUS_LABEL[self.store.get_order(order_no)['status']]}」，無法由客人取消，請洽店家。")]
        for sid in self._staff():
            self.line.push(sid, [fx.text(f"客人已取消訂單 {order_no}")])
        return [fx.text(f"訂單 {order_no} 已取消。")]

    # ------------------------------------------------------------ 店員
    def _order_no(self, raw: str) -> str:
        raw = raw.strip().lstrip("#")
        if raw.isdigit() and len(raw) <= 3:  # 只打流水號 → 視為今日
            return f"{self.clock():%y%m%d}-{int(raw):03d}"
        return raw

    def _staff_list(self, uid) -> list[dict]:
        if not self.is_staff(uid):
            return [fx.text("此指令僅限店員使用。")]
        rows = self.store.list_orders(ACTIVE, limit=10)
        return [fx.staff_order_flex(o) for o in rows[:5]] or [fx.text("目前沒有待處理訂單。")]

    def _staff_status(self, uid, order_no, new) -> list[dict]:
        if not self.is_staff(uid):  # 每次都驗證，不信任按鈕來源
            return [fx.text("此指令僅限店員使用。")]
        o = self.store.get_order(order_no)
        if not o or new not in STATUS_LABEL:
            return [fx.text("找不到這筆訂單或狀態不正確。")]
        if o["status"] == new:
            return [fx.text(f"訂單 {order_no} 已經是「{STATUS_LABEL[new]}」。")]
        if new not in TRANSITIONS[o["status"]] or not self.store.set_status(order_no, o["status"], new, self.clock()):
            cur = self.store.get_order(order_no)["status"]
            return [fx.text(f"訂單 {order_no} 目前是「{STATUS_LABEL[cur]}」，不能改成「{STATUS_LABEL[new]}」。")]
        o = self.store.get_order(order_no)
        extra = f"取餐時間 {o['pickup_at'][11:16]}。" if new == "ready" else ""
        ok = self.line.push(o["user_id"], [fx.text(f"訂單 {order_no} {CUSTOMER_MSG[new]}{extra}")])
        return [fx.text(f"已更新 {order_no} → {STATUS_LABEL[new]}（{'已通知客人' if ok else '通知客人失敗，請改以其他方式聯絡'}）"),
                fx.staff_order_flex(o)]
