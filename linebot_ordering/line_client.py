"""LINE Messaging API 客戶端與簽章驗證（不依賴 LINE SDK）。

沿用：簽章驗證與 reply / push 呼叫模式取自作者另一個開源專案 shop-agent（MIT），
parse_line_events 為擴充版（支援 postback 與 webhookEventId）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from typing import Iterator

import httpx

from .config import env

log = logging.getLogger("linebot_ordering.line")

LINE_REPLY_URL = "https://api.line.me/v2/bot/message/reply"
LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"


def verify_line_signature(secret: str, body: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    digest = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(digest.encode(), signature.encode())  # 用 bytes：含非 ASCII 的簽章不會丟 TypeError


def parse_line_events(payload: dict) -> Iterator[tuple[str, str, str, str, str | None]]:
    """回傳 (event_id, user_id, kind, data, reply_token)；kind 為 "text" 或 "postback"。"""
    for ev in payload.get("events", []):
        if not isinstance(ev, dict):
            continue
        user_id = (ev.get("source") or {}).get("userId")
        if not user_id:
            continue
        eid, token, typ = str(ev.get("webhookEventId") or ""), ev.get("replyToken"), ev.get("type")
        if typ == "message":
            m = ev.get("message") or {}
            if m.get("type") == "text" and m.get("text") is not None:
                yield eid, user_id, "text", str(m["text"]), token
        elif typ == "postback":
            data = (ev.get("postback") or {}).get("data")
            if data:
                yield eid, user_id, "postback", str(data), token


class LineClient:
    """reply / push；LINE_REPLY_DISABLED=1 時只記 log 不送出（本機試跑用）。"""

    def __init__(self, access_token: str | None = None, disabled: bool | None = None,
                 http_client: httpx.Client | None = None):
        self.access_token = env("LINE_CHANNEL_ACCESS_TOKEN") if access_token is None else access_token
        self.disabled = (env("LINE_REPLY_DISABLED") == "1") if disabled is None else disabled
        self._http = http_client

    def _post(self, url: str, payload: dict) -> bool:
        if self.disabled:
            log.info("LINE_REPLY_DISABLED=1，略過 POST %s", url)
            return True
        if not self.access_token:
            log.warning("LINE_CHANNEL_ACCESS_TOKEN 未設定，略過傳送")
            return False
        try:
            r = (self._http or httpx).post(url, json=payload, timeout=15,
                                           headers={"Authorization": f"Bearer {self.access_token}"})
            r.raise_for_status()
            return True
        except httpx.HTTPError as e:
            log.error("LINE API 呼叫失敗：%s", type(e).__name__)  # 不記錄 URL/標頭，避免洩漏 token
            return False

    def reply(self, reply_token: str | None, messages: list[dict]) -> bool:
        if not reply_token or not messages:
            return False
        return self._post(LINE_REPLY_URL, {"replyToken": reply_token, "messages": messages[:5]})

    def push(self, to: str, messages: list[dict]) -> bool:
        if not to or not messages:
            return False
        return self._post(LINE_PUSH_URL, {"to": to, "messages": messages[:5]})
