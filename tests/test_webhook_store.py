import base64
import hashlib
import hmac
import json
import threading

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import ROOT
from linebot_ordering.line_client import LineClient, parse_line_events, verify_line_signature
from linebot_ordering.main import create_router
from linebot_ordering.store import SQLiteStore
from tests.conftest import CUST, STAFF, FakeLine

SECRET = "test-secret"


def sign(body: bytes, secret=SECRET) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


@pytest.fixture
def client(flow, line):
    app = FastAPI()
    app.include_router(create_router(flow, SECRET, line))
    return TestClient(app)


def post(client, payload, sig=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    return client.post("/webhook/line", content=body, headers={"X-Line-Signature": sig if sig is not None else sign(body)})


def ev(text, eid="e1", uid=CUST, typ="text"):
    e = {"webhookEventId": eid, "replyToken": "rt-" + eid, "source": {"userId": uid}}
    if typ == "text":
        return {**e, "type": "message", "message": {"type": "text", "text": text}}
    return {**e, "type": "postback", "postback": {"data": text}}


def test_signature_rules():
    body = b'{"events":[]}'
    assert verify_line_signature(SECRET, body, sign(body))
    assert not verify_line_signature(SECRET, body, sign(body, "other"))
    assert not verify_line_signature(SECRET, body, "")
    assert not verify_line_signature("", body, sign(body, ""))  # 未設定 secret 一律拒絕
    assert not verify_line_signature(SECRET, body, "簽章含中文")  # 非 ASCII 不能 500


def test_webhook_rejects_bad_signature(client, line):
    assert post(client, {"events": [ev("菜單")]}, sig="bad").status_code == 403
    assert post(client, {"events": [ev("菜單")]}, sig="").status_code == 403
    assert line.replies == []


def test_webhook_bad_bodies(client):
    assert post(client, None, raw=b"not json").status_code == 400
    assert post(client, None, raw=b"[1,2]").status_code == 400
    assert post(client, None, raw=b"x" * 1_000_001).status_code == 413
    assert post(client, {"events": ["junk", 1, {"source": {}}]}).json()["handled"] == 0


def test_webhook_replies_with_menu(client, line):
    r = post(client, {"events": [ev("菜單")]})
    assert r.status_code == 200 and r.json()["handled"] == 1
    token, msgs = line.replies[0]
    assert token == "rt-e1" and any(m["type"] == "flex" for m in msgs)


def test_webhook_dedupes_redelivered_event(client, line, flow):
    # 同一個 webhookEventId 重送，不能重複建單
    for _ in range(2):
        post(client, {"events": [ev("a=pick&i=s01", "e1", typ="pb")]})
    assert len(line.replies) == 1
    # 失敗的事件要能重送：讓 flow 丟例外
    orig = flow.handle
    flow.handle = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    assert post(client, {"events": [ev("菜單", "e2")]}).json()["handled"] == 0
    flow.handle = orig
    assert post(client, {"events": [ev("菜單", "e2")]}).json()["handled"] == 1


def test_webhook_end_to_end_order(client, line, flow):
    steps = [("a=pick&i=s01", "pb"), ("a=qty&v=2", "pb"), ("a=checkout", "pb"), ("1530", "text"), ("不要辣", "text")]
    for n, (d, k) in enumerate(steps):
        post(client, {"events": [ev(d, f"s{n}", typ=k)]})
    post(client, {"events": [ev("a=confirm&t=100", "s9", typ="pb")]})
    o = flow.store.get_order("261207-001")
    assert o["total"] == 100 and o["note"] == "不要辣"
    post(client, {"events": [ev("製作中 1", "s10", uid=STAFF)]})
    assert flow.store.get_order("261207-001")["status"] == "preparing"
    assert any(to == CUST for to, _ in line.pushes)


def test_parse_events_ignores_unsupported():
    p = {"events": [{"type": "follow", "source": {"userId": "U"}},
                    {"type": "message", "message": {"type": "image"}, "source": {"userId": "U"}},
                    {"type": "message", "message": {"type": "text", "text": "hi"}, "source": {"userId": "U"}}]}
    assert [e[2:4] for e in parse_line_events(p)] == [("text", "hi")]


def test_line_client_uses_bearer_and_never_calls_real_api():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200 if "reply" in req.url.path else 500, json={})
    c = LineClient("tok", False, httpx.Client(transport=httpx.MockTransport(handler)))
    assert c.reply("rt", [{"type": "text", "text": "x"}]) is True
    assert c.push("U1", [{"type": "text", "text": "x"}]) is False  # 500 → False 不丟例外
    assert seen[0].headers["authorization"] == "Bearer tok"
    assert json.loads(seen[0].content)["replyToken"] == "rt"
    assert LineClient("", False).push("U", [{"type": "text", "text": "x"}]) is False  # 沒 token 不送
    assert LineClient("", True).push("U", [{"type": "text", "text": "x"}]) is True  # disabled 不送但視為成功


# ---- 儲存層 ----
def test_order_numbers_unique_under_threads(tmp_path):
    st = SQLiteStore(tmp_path / "t.db")
    from tests.conftest import Clock
    now, nos = Clock()(), []

    def work():
        for _ in range(10):
            nos.append(st.create_order("U", [], 0, now.isoformat(), "", now)["order_no"])
    ts = [threading.Thread(target=work) for _ in range(5)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(set(nos)) == 50


def test_set_status_is_compare_and_set(store):
    from tests.conftest import Clock
    now = Clock()()
    o = store.create_order("U", [], 0, now.isoformat(), "", now)
    assert store.set_status(o["order_no"], "pending", "preparing", now)
    assert not store.set_status(o["order_no"], "pending", "preparing", now)  # 期望狀態已過期
    assert not store.set_status(o["order_no"], "preparing", "pending", now)  # 非法轉換
    assert not store.set_status("nope", "pending", "preparing", now)


def test_session_persists_across_store_reopen(tmp_path):
    from tests.conftest import Clock
    now = Clock()()
    SQLiteStore(tmp_path / "p.db").save_session("U", {"cart": [1]}, now)
    assert SQLiteStore(tmp_path / "p.db").get_session("U") == {"cart": [1]}


def test_sql_injection_strings_are_inert(flow):
    flow.handle(CUST, "postback", "a=pick&i=' OR 1=1 --")
    flow.handle(CUST, "text", "完成 1'; DROP TABLE orders;--")
    assert flow.store.list_orders() == []
    flow.store.get_session("x'; DROP TABLE sessions;--")


# ---- 啟動設定與畸形輸入（品質補強）----
def test_create_app_missing_secret_is_friendly(monkeypatch):
    from linebot_ordering.main import create_app
    monkeypatch.delenv("LINE_CHANNEL_SECRET", raising=False)
    with pytest.raises(SystemExit) as e:
        create_app()
    assert "LINE_CHANNEL_SECRET" in str(e.value) and ".env" in str(e.value)


def test_create_app_bad_menu_path_is_friendly(monkeypatch, tmp_path):
    from linebot_ordering.main import create_app
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "x")
    monkeypatch.setenv("MENU_PATH", str(tmp_path / "nope.json"))
    with pytest.raises(SystemExit) as e:
        create_app()
    assert "找不到菜單檔" in str(e.value)


def test_create_app_unwritable_db_is_friendly(monkeypatch, tmp_path):
    from linebot_ordering.main import create_app
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "x")
    monkeypatch.setenv("MENU_PATH", str(ROOT / "menu.json"))
    (tmp_path / "f").write_text("x")  # 父層是檔案 → 無法建立資料庫
    monkeypatch.setenv("DB_PATH", str(tmp_path / "f" / "a.db"))
    with pytest.raises(SystemExit) as e:
        create_app()
    assert "DB_PATH" in str(e.value)


def test_create_app_ok(monkeypatch, tmp_path):
    from linebot_ordering.main import create_app
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "x")
    monkeypatch.setenv("MENU_PATH", str(ROOT / "menu.json"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "a.db"))
    assert create_app().title == "linebot-ordering"
