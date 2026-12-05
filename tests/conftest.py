from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from linebot_ordering.config import TAIPEI
from linebot_ordering.flow import Flow
from linebot_ordering.menu import Menu
from linebot_ordering.store import SQLiteStore

ROOT = Path(__file__).resolve().parent.parent
STAFF, CUST = "U_staff", "U_cust"


class FakeLine:
    """記錄 reply / push，不做任何網路請求。"""

    def __init__(self, push_ok=True):
        self.pushes: list[tuple[str, list[dict]]] = []
        self.replies: list[tuple[str, list[dict]]] = []
        self.push_ok = push_ok

    def push(self, to, messages):
        self.pushes.append((to, messages))
        return self.push_ok

    def reply(self, token, messages):
        self.replies.append((token, messages))
        return True


class Clock:
    def __init__(self, h=14, m=0):
        self.t = datetime(2026, 12, 7, h, m, tzinfo=TAIPEI)  # 週一

    def __call__(self):
        return self.t


@pytest.fixture
def menu():
    return Menu.load(ROOT / "menu.json")


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def line():
    return FakeLine()


@pytest.fixture
def store():
    return SQLiteStore(":memory:")


@pytest.fixture
def flow(menu, store, line, clock):
    return Flow(menu, store, line, staff=frozenset({STAFF}), clock=clock)


def texts(msgs) -> str:
    """把訊息串成純文字，方便斷言。"""
    return json.dumps(msgs, ensure_ascii=False)


def add_item(flow, uid, item_id, *choices, qty=1):
    """模擬客人點 pick → 依序按選項（choices 為 postback 字串）→ 數量。"""
    flow.handle(uid, "postback", f"a=pick&i={item_id}")
    for c in choices:
        flow.handle(uid, "postback", c)
    return flow.handle(uid, "postback", f"a=qty&v={qty}")


def place_order(flow, uid=CUST):
    add_item(flow, uid, "t01", "a=set&k=size&v=M", "a=set&k=sugar&v=half", "a=set&k=ice&v=less")
    flow.handle(uid, "postback", "a=checkout")
    flow.handle(uid, "postback", "a=pk&v=asap")
    msgs = flow.handle(uid, "postback", "a=nonote")
    total = flow.menu.price_cart(flow.store.get_session(uid)["cart"])[1]
    return flow.handle(uid, "postback", f"a=confirm&t={total}"), msgs
