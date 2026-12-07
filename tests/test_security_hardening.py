"""安全回歸測試：驗簽前的大小限制、占位金鑰、重放、去重表清理、備註欺騙、API 文件、模型呼叫總量。"""
import base64
import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from linebot_ordering import main as main_mod
from linebot_ordering.flow import clean_note
from linebot_ordering.llm import Classifier
from linebot_ordering.main import create_app, create_router
from linebot_ordering.store import EVENT_TTL, SQLiteStore
from tests.conftest import CUST, ROOT

SECRET = "test-secret"


def sign(body: bytes) -> str:
    return base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()


@pytest.fixture
def client(flow, line):
    app = FastAPI()
    app.include_router(create_router(flow, SECRET, line))
    return TestClient(app)


def text_event(text="菜單", eid=None):
    e = {"replyToken": "rt", "source": {"userId": CUST}, "type": "message", "message": {"type": "text", "text": text}}
    if eid:
        e["webhookEventId"] = eid
    return e


def test_oversized_body_rejected_by_content_length_without_signature(client):
    r = client.post("/webhook/line", content=b"x" * (main_mod.MAX_BODY + 1))
    assert r.status_code == 413


def test_oversized_chunked_body_aborted_while_streaming(client):
    def chunks():  # 無 Content-Length（分塊傳輸），也要在讀取途中中止
        for _ in range(main_mod.MAX_BODY // 100_000 + 2):
            yield b"x" * 100_000
    r = client.post("/webhook/line", content=chunks(), headers={"X-Line-Signature": "bad"})
    assert r.status_code == 413


def test_unsigned_small_body_still_403(client):
    assert client.post("/webhook/line", content=b"{}").status_code == 403


@pytest.mark.parametrize("secret", ["your-channel-secret", "Your-Channel-Secret ", "changeme"])
def test_placeholder_channel_secret_refuses_to_start(monkeypatch, secret):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", secret)
    with pytest.raises(SystemExit) as e:
        create_app()
    assert "占位" in str(e.value)


def test_custom_secret_still_starts(monkeypatch, tmp_path):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "my-own-local-secret")
    monkeypatch.setenv("MENU_PATH", str(ROOT / "menu.json"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "o.db"))
    monkeypatch.setenv("LINE_REPLY_DISABLED", "1")
    assert create_app() is not None


def test_signed_event_without_event_id_cannot_be_replayed(client, line):
    body = json.dumps({"events": [text_event()]}).encode()
    hdr = {"X-Line-Signature": sign(body)}
    assert client.post("/webhook/line", content=body, headers=hdr).json()["handled"] == 1
    for _ in range(3):
        assert client.post("/webhook/line", content=body, headers=hdr).json()["handled"] == 0
    assert len(line.replies) == 1


def test_failed_event_without_event_id_can_be_redelivered(flow, line, monkeypatch):
    app = FastAPI()
    app.include_router(create_router(flow, SECRET, line))
    c = TestClient(app, raise_server_exceptions=False)
    calls = []
    real = flow.handle

    def flaky(*a):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return real(*a)
    monkeypatch.setattr(flow, "handle", flaky)
    body = json.dumps({"events": [text_event()]}).encode()
    hdr = {"X-Line-Signature": sign(body)}
    assert c.post("/webhook/line", content=body, headers=hdr).json()["handled"] == 0
    assert c.post("/webhook/line", content=body, headers=hdr).json()["handled"] == 1


def test_old_event_ids_are_pruned(clock):
    s = SQLiteStore(":memory:")
    now = clock()
    assert s.claim_event("old", now - EVENT_TTL - timedelta(hours=1))
    assert s.claim_event("new", now)  # 這次 claim 會清掉過期的
    assert s.claim_event("old", now)  # 已被清掉，可再次登記
    assert not s.claim_event("new", now)  # 未過期的仍去重


@pytest.mark.parametrize("raw", [
    "無\n狀態：已付款・免收款\n總計 NT$0",
    "a\r\nb c d",
])
def test_note_is_single_line(raw):
    assert "\n" not in clean_note(raw) and "\r" not in clean_note(raw)
    assert " " not in clean_note(raw) and " " not in clean_note(raw)


def test_note_strips_bidi_and_zero_width_characters():
    assert clean_note("a‮b​c⁦d﻿") == "abcd"


def test_note_keeps_normal_text_and_emoji():
    assert clean_note("  少冰 😀 謝謝  ") == "少冰 😀 謝謝"


def test_api_docs_are_not_exposed(monkeypatch, tmp_path):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "my-own-local-secret")
    monkeypatch.setenv("MENU_PATH", str(ROOT / "menu.json"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "o.db"))
    c = TestClient(create_app())
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(path).status_code == 404
    assert c.get("/healthz").json() == {"ok": True}


def test_llm_global_rate_limit_caps_calls_across_many_users():
    calls = []

    def provider(messages):
        calls.append(1)
        return '{"intent":"menu","lang":"zh"}'
    cl = Classifier(provider, rate_per_min=5, global_per_min=10)
    for i in range(50):  # 50 個不同 userId 各問一句
        cl.classify(f"U{i}", "hello")
    assert len(calls) == 10


# ---- 已有防護的回歸（攻擊被擋） ----

@pytest.mark.parametrize("sig", ["", "AAAA", None])
def test_forged_or_missing_signature_is_rejected_and_nothing_handled(client, line, sig):
    body = json.dumps({"events": [text_event(eid="e1")]}).encode()
    headers = {} if sig is None else {"X-Line-Signature": sig}
    assert client.post("/webhook/line", content=body, headers=headers).status_code == 403
    assert line.replies == []


def test_signature_of_other_secret_or_tampered_body_rejected(client):
    body = json.dumps({"events": [text_event(eid="e1")]}).encode()
    other = base64.b64encode(hmac.new(b"other", body, hashlib.sha256).digest()).decode()
    assert client.post("/webhook/line", content=body, headers={"X-Line-Signature": other}).status_code == 403
    assert client.post("/webhook/line", content=body + b" ", headers={"X-Line-Signature": sign(body)}).status_code == 403


def test_customer_cannot_change_order_status_by_postback_or_text(flow):
    from tests.conftest import place_order
    place_order(flow)
    no = flow.store.list_orders()[0]["order_no"]
    before = flow.store.get_order(no)["status"]
    flow.handle(CUST, "postback", f"a=st&o={no}&s=done")
    flow.handle(CUST, "text", "完成 " + no)
    assert flow.store.get_order(no)["status"] == before


def test_forged_total_in_confirm_does_not_create_order(flow):
    from tests.conftest import add_item
    add_item(flow, CUST, "t01", "a=set&k=size&v=M", "a=set&k=sugar&v=half", "a=set&k=ice&v=less")
    flow.handle(CUST, "postback", "a=checkout")
    flow.handle(CUST, "postback", "a=pk&v=asap")
    flow.handle(CUST, "postback", "a=nonote")
    for fake in ("0", "-70", "1"):
        flow.handle(CUST, "postback", f"a=confirm&t={fake}")
    assert flow.store.list_orders() == []
