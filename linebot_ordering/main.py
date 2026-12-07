"""FastAPI 入口。獨立啟動：uvicorn linebot_ordering.main:app；
掛進既有 FastAPI（如 shop-agent）：app.include_router(create_router(flow, secret))。"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3

from fastapi import APIRouter, FastAPI, Header, HTTPException, Request

from .config import env, now_taipei
from .flow import Flow
from .line_client import LineClient, parse_line_events, verify_line_signature
from .llm import classifier_from_env
from .menu import Menu, MenuError
from .store import SQLiteStore

log = logging.getLogger("linebot_ordering")
MAX_BODY = 1_000_000


def create_router(flow: Flow, channel_secret: str, line: LineClient) -> APIRouter:
    router = APIRouter()

    @router.post("/webhook/line")
    async def webhook(request: Request, x_line_signature: str = Header(default="", alias="X-Line-Signature")):
        body = await request.body()
        if len(body) > MAX_BODY:
            raise HTTPException(413, "body too large")
        if not verify_line_signature(channel_secret, body, x_line_signature):  # 先驗簽，再解析
            raise HTTPException(403, "invalid signature")
        try:
            payload = json.loads(body)
        except ValueError:
            raise HTTPException(400, "invalid json")
        if not isinstance(payload, dict):
            raise HTTPException(400, "invalid payload")
        handled = 0
        for eid, uid, kind, data, token in parse_line_events(payload):
            # LINE 可能重送同一事件；用 webhookEventId 持久化去重，避免重複建單／重複通知
            if eid and not flow.store.claim_event(eid, now_taipei()):
                continue
            try:
                msgs = await asyncio.to_thread(flow.handle, uid, kind, data)
                await asyncio.to_thread(line.reply, token, msgs)
                handled += 1
            except Exception:
                if eid:
                    flow.store.release_event(eid)  # 處理失敗 → 允許重送後再處理
                log.exception("處理 LINE 事件失敗")
        return {"ok": True, "handled": handled}

    return router


def create_app() -> FastAPI:
    """啟動時檢查必填設定；缺了就用一行白話訊息結束，不印 traceback。"""
    if not env("LINE_CHANNEL_SECRET"):
        raise SystemExit("❌ 缺少 LINE_CHANNEL_SECRET。請複製 .env.example 成 .env、填入 LINE Developers 的 Channel secret，"
                         "並用 `set -a; source .env; set +a` 載入；只想本機試跑可填任意字串。")
    try:
        menu = Menu.load(env("MENU_PATH", "./menu.json"))
    except MenuError as e:
        raise SystemExit(f"❌ 菜單載入失敗：{e}") from None
    try:
        store = SQLiteStore(env("DB_PATH", "./data/ordering.db"))
    except (OSError, sqlite3.Error) as e:
        raise SystemExit(f"❌ 無法開啟資料庫 {env('DB_PATH', './data/ordering.db')}：{e}。請確認 DB_PATH 的資料夾存在且可寫。") from None
    line = LineClient()
    flow = Flow(menu, store, line, llm=classifier_from_env())
    if not flow._staff():
        log.warning("STAFF_USER_IDS 未設定：沒有人會收到新訂單通知，也沒有人能改訂單狀態")
    app = FastAPI(title="linebot-ordering")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    app.include_router(create_router(flow, env("LINE_CHANNEL_SECRET"), line))
    return app


def __getattr__(name: str):  # 讓 `uvicorn linebot_ordering.main:app` 在匯入時才建立（測試匯入本模組不需要菜單/環境）
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
