"""環境變數與時間工具。台灣無日光節約時間，固定 UTC+8，不依賴 tzdata。"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def now_taipei() -> datetime:
    return datetime.now(TAIPEI)


def staff_ids() -> frozenset[str]:
    return frozenset(x.strip() for x in env("STAFF_USER_IDS").split(",") if x.strip())
