"""一鍵 demo：python -m linebot_ordering.demo
用虛構店家與虛構使用者，在本機跑完「點餐→店員改狀態→客人收到通知」，不連網、不呼叫 LINE。"""
from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path

from .config import TAIPEI
from .flow import Flow
from .menu import Menu
from .store import SQLiteStore, export_orders_csv

ROOT = Path(__file__).resolve().parent.parent
CUST, STAFF = "U_demo_customer", "U_demo_staff"


def show(msg: dict) -> str:
    if msg["type"] == "flex":
        return f"[Flex] {msg['altText']}"
    q = " ".join(f"〔{i['action']['label']}〕" for i in msg.get("quickReply", {}).get("items", []))
    return msg["text"] + (f"\n    {q}" if q else "")


class PrintLine:
    def push(self, to, messages):
        who = "店員" if to == STAFF else "客人"
        for m in messages:
            print(f"  📣 推播給{who}：{show(m)}".replace("\n", "\n     "))
        return True


def main() -> None:
    clock = lambda: datetime(2026, 12, 7, 14, 0, tzinfo=TAIPEI)  # noqa: E731  固定時間，輸出可重現
    with tempfile.TemporaryDirectory() as d:
        store = SQLiteStore(Path(d) / "demo.db")
        flow = Flow(Menu.load(ROOT / "menu.json"), store, PrintLine(), staff=frozenset({STAFF}), clock=clock)

        def say(uid, kind, data):
            who = "客人" if uid == CUST else "店員"
            print(f"\n{who} ▶ {data}")
            for m in flow.handle(uid, kind, data):
                print("  Bot: " + show(m).replace("\n", "\n     "))

        print("== 虛構飲料店「晴天飲品」點餐 demo（全部資料為虛構，時間固定為 2026-12-07 14:00）==")
        say(CUST, "text", "菜單")
        say(CUST, "postback", "a=cat&c=1")
        say(CUST, "postback", "a=pick&i=m01")
        for d in ("a=set&k=size&v=L", "a=set&k=sugar&v=half", "a=set&k=ice&v=less", "a=tp&v=pearl", "a=tpdone", "a=qty&v=2"):
            say(CUST, "postback", d)
        say(CUST, "postback", "a=checkout")
        say(CUST, "text", "15:30")
        say(CUST, "text", "吸管要紙吸管")
        say(CUST, "postback", "a=confirm&t=150")
        say(CUST, "postback", "a=confirm&t=150")  # 重複按（重送）：不會建第二張單
        for cmd in ("製作中 1", "可取餐 1", "完成 1"):
            say(STAFF, "text", cmd)
        say(CUST, "text", "完成 1")  # 非店員
        print("\n== orders.csv 匯出（欄位相容 shop-agent）==")
        print(export_orders_csv(store.list_orders(("done",))))


if __name__ == "__main__":
    main()
