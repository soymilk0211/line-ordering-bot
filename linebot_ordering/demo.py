"""一鍵 demo：python -m linebot_ordering.demo        （中文）
            python -m linebot_ordering.demo en     （English）
用虛構店家與虛構使用者，在本機跑完「點餐→店員改狀態→客人收到通知」，不連網、不呼叫 LINE。"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .config import TAIPEI
from .flow import Flow
from .i18n import LangSettings
from .menu import Menu
from .store import SQLiteStore, export_orders_csv

ROOT = Path(__file__).resolve().parent.parent
CUST, STAFF = "U_demo_customer", "U_demo_staff"


# 示範用腳本（每種語言一份指令與說明）；實際回覆文案在 locales/*.json
SCRIPT = {
    "zh_TW": {"menu": "菜單", "time": "15:30", "note": "吸管要紙吸管", "staff": ("製作中 1", "可取餐 1", "完成 1"), "other": "完成 1",
              "title": "== 虛構飲料店「晴天飲品」點餐 demo（全部資料為虛構，時間固定為 2026-12-07 14:00）==",
              "csv": "\n== orders.csv 匯出（欄位相容 shop-agent）==", "who": ("客人", "店員"), "push": "📣 推播給{who}：", "bot": "Bot"},
    "en": {"menu": "menu", "time": "3:30 PM", "note": "paper straw please", "staff": ("preparing 1", "ready 1", "done 1"), "other": "done 1",
           "title": "== Fictional drink shop demo (all data is made up; clock fixed at 2026-12-07 14:00) ==",
           "csv": "\n== orders.csv export (columns compatible with shop-agent) ==", "who": ("Customer", "Staff"), "push": "📣 Push to {who}: ", "bot": "Bot"},
}


def show(msg: dict) -> str:
    if msg["type"] == "flex":
        return f"[Flex] {msg['altText']}"
    q = " ".join(f"〔{i['action']['label']}〕" for i in msg.get("quickReply", {}).get("items", []))
    return msg["text"] + (f"\n    {q}" if q else "")


class PrintLine:
    def __init__(self, sc):
        self.sc = sc

    def push(self, to, messages):
        who = self.sc["who"][1] if to == STAFF else self.sc["who"][0]
        for m in messages:
            print(f"  {self.sc['push'].format(who=who)}{show(m)}".replace("\n", "\n     "))
        return True


def main(lang: str = "zh_TW") -> None:
    sc = SCRIPT[lang]
    clock = lambda: datetime(2026, 12, 7, 14, 0, tzinfo=TAIPEI)  # noqa: E731  固定時間，輸出可重現
    with tempfile.TemporaryDirectory() as d:
        store = SQLiteStore(Path(d) / "demo.db")
        flow = Flow(Menu.load(ROOT / "menu.json"), store, PrintLine(sc), staff=frozenset({STAFF}), clock=clock,
                    lang=LangSettings(lang, False))  # 固定語言，輸出可重現

        def say(uid, kind, data):
            who = sc["who"][0] if uid == CUST else sc["who"][1]
            print(f"\n{who} ▶ {data}")
            for m in flow.handle(uid, kind, data):
                print(f"  {sc['bot']}: " + show(m).replace("\n", "\n     "))

        print(sc["title"])
        say(CUST, "text", sc["menu"])
        say(CUST, "postback", "a=cat&c=1")
        say(CUST, "postback", "a=pick&i=m01")
        for d in ("a=set&k=size&v=L", "a=set&k=sugar&v=half", "a=set&k=ice&v=less", "a=tp&v=pearl", "a=tpdone", "a=qty&v=2"):
            say(CUST, "postback", d)
        say(CUST, "postback", "a=checkout")
        say(CUST, "text", sc["time"])
        say(CUST, "text", sc["note"])
        say(CUST, "postback", "a=confirm&t=150")
        say(CUST, "postback", "a=confirm&t=150")  # 重複按（重送）：不會建第二張單
        for cmd in sc["staff"]:
            say(STAFF, "text", cmd)
        say(CUST, "text", sc["other"])  # 非店員
        print(sc["csv"])
        print(export_orders_csv(store.list_orders(("done",))))


if __name__ == "__main__":
    main("en" if sys.argv[1:] == ["en"] else "zh_TW")
