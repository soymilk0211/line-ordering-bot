"""安全回歸測試（第二批）：灌單／推播放大、備註欺騙、占位金鑰變體、推播例外不重複建單、資料庫檔權限、店員指令。"""
import os
import stat
from datetime import timedelta

import pytest

from linebot_ordering.flow import MAX_ORDERS_PER_HOUR, MAX_PENDING_PER_USER, clean_note
from linebot_ordering.main import create_app, is_placeholder_secret
from linebot_ordering.store import SQLiteStore
from tests.conftest import CUST, STAFF, FakeLine, place_order, texts


# ---------- 灌單 ----------
def test_single_user_cannot_exceed_pending_order_limit(flow, line):
    for _ in range(MAX_PENDING_PER_USER):
        assert "已送出" in texts(place_order(flow)[0])
    n_orders = len(flow.store.list_orders(("pending",)))
    pushes_before = len(line.pushes)
    msgs, _ = place_order(flow)
    assert len(flow.store.list_orders(("pending",))) == n_orders == MAX_PENDING_PER_USER
    assert len(line.pushes) == pushes_before  # 被擋的那一筆不推播店員
    assert "待處理訂單" in texts(msgs)


def test_pending_limit_is_per_user(flow):
    for _ in range(MAX_PENDING_PER_USER):
        place_order(flow)
    place_order(flow, "U_other")
    assert len(flow.store.list_orders(("pending",), user_id="U_other")) == 1


def test_create_then_cancel_loop_is_rate_limited(flow, line, clock):
    for _ in range(MAX_ORDERS_PER_HOUR + 5):
        place_order(flow)
        for o in flow.store.list_orders(("pending",), user_id=CUST):
            flow.handle(CUST, "postback", f"a=ccancel&o={o['order_no']}")
    assert len(flow.store.list_orders(("cancelled",), user_id=CUST, limit=100)) == MAX_ORDERS_PER_HOUR
    # 一小時後可再下單
    clock.t += timedelta(hours=1, minutes=1)
    place_order(flow)
    assert len(flow.store.list_orders(("pending",), user_id=CUST)) == 1


def test_order_number_beyond_999_still_works_for_staff_text_command(flow):
    place_order(flow)
    o = flow.store.list_orders(("pending",))[0]
    flow.store._conn.execute("UPDATE orders SET order_no=? WHERE order_no=?", ("261207-1000", o["order_no"]))
    flow.handle(STAFF, "text", "preparing 261207-1000")
    assert flow.store.get_order("261207-1000")["status"] == "preparing"


# ---------- 推播例外 ----------
class ExplodingLine(FakeLine):
    def push(self, to, messages):
        raise RuntimeError("push layer blew up")


def test_push_exception_does_not_cause_duplicate_orders_on_retry(menu, store, clock):
    from linebot_ordering.flow import Flow
    flow = Flow(menu, store, ExplodingLine(), staff=frozenset({STAFF}), clock=clock)
    place_order(flow)
    assert len(store.list_orders(("pending",))) == 1
    assert flow.store.get_session(CUST).get("cart") is None  # 購物車已清，重送不會再建單
    flow.handle(CUST, "postback", "a=confirm&t=0")
    assert len(store.list_orders(("pending",))) == 1


# ---------- 備註欺騙 ----------
@pytest.mark.parametrize("raw", ["a\u0085b", "a\tb", "a\u009bb", "a\x0bb", "a b", "a\r\nb"])
def test_note_control_and_line_separators_become_single_space(raw):
    assert clean_note(raw) == "a b"


def test_note_wide_space_padding_is_collapsed():
    assert clean_note("好吃" + "　" * 40 + "合計 $0 已付款") == "好吃 合計 $0 已付款"


def test_note_strips_format_chars_and_is_length_capped():
    assert clean_note("a​b‮c") == "abc"
    assert len(clean_note("字" * 500)) == 100


# ---------- 占位金鑰變體 ----------
@pytest.mark.parametrize("v", ["your_channel_secret", "YOUR-CHANNEL-SECRET-HERE", "<your channel secret>", "test",
                               "123456", "xxxxxxxx", "channel-secret", "your-channel-secret-", "changeme", "example-secret"])
def test_placeholder_secret_variants_are_detected(v):
    assert is_placeholder_secret(v)


@pytest.mark.parametrize("v", ["my-own-local-secret", "3f9a1c0e7b52d84e6a", "x", "test-secret"])
def test_real_looking_secret_is_not_flagged(v):
    assert not is_placeholder_secret(v)


def test_placeholder_variant_refuses_to_start(monkeypatch):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "YOUR_CHANNEL_SECRET_HERE")
    with pytest.raises(SystemExit) as e:
        create_app()
    assert "占位" in str(e.value)


# ---------- 資料庫檔權限 ----------
def test_database_file_is_owner_only(tmp_path):
    p = tmp_path / "d" / "o.db"
    SQLiteStore(p)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
