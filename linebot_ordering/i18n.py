"""多語系：語言檔載入、翻譯、語言偵測、指令別名比對。

新增語言：在 locales/ 放一個 <code>.json（鍵與 zh_TW.json 對齊，tests 會檢查），
菜單用 name_<code>／desc_<code> 欄位補翻譯即可；不需改程式。
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from .config import env

log = logging.getLogger("linebot_ordering.i18n")
LOCALE_DIR = Path(__file__).parent / "locales"
FALLBACK = "zh_TW"  # 缺 key 時最後的退路
_CJK = re.compile(r"[㐀-䶿一-鿿]")
_LATIN = re.compile(r"[A-Za-z]")
_EDGE_PUNCT = " \t\r\n.,!?;:~。，！？；：、～…"


@lru_cache(maxsize=1)
def catalogs() -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(LOCALE_DIR.glob("*.json"))}


def detect_lang(text: str) -> str | None:
    """含中文字 → zh_TW；否則含英文字母 → en；空字串／純數字／emoji → None（沿用原本語言）。"""
    if _CJK.search(text or ""):
        return "zh_TW"
    if _LATIN.search(text or ""):
        return "en"
    return None


@dataclass(frozen=True)
class LangSettings:
    default: str = "zh_TW"
    auto_detect: bool = True

    @classmethod
    def from_env(cls) -> "LangSettings":
        d = env("DEFAULT_LANG", "zh_TW").strip()
        if d not in catalogs():
            log.warning("DEFAULT_LANG=%s 沒有對應的語言檔（可用：%s），改用 zh_TW", d, "、".join(catalogs()))
            d = "zh_TW"
        return cls(d, env("LANG_AUTO_DETECT", "1").strip().lower() not in ("0", "false", "no", "off"))


class Tr:
    """綁定語言的翻譯器：tr("key", n=1)。缺 key → 退回 zh_TW → 仍沒有就回傳 key 本身，不丟例外。"""

    def __init__(self, lang: str = FALLBACK, default: str = FALLBACK):
        cats = catalogs()
        self.lang = lang if lang in cats else default
        self._default = default if default in cats else FALLBACK

    def __call__(self, key: str, **kw) -> str:
        cats = catalogs()
        for code in (self.lang, self._default, FALLBACK):
            v = cats.get(code, {}).get(key)
            if isinstance(v, str):
                try:
                    return v.format(**kw)
                except (KeyError, IndexError, ValueError):
                    log.warning("語言檔 %s 的 %s 缺少參數", code, key)
                    return v
        log.warning("語言檔缺少 key：%s", key)
        return key

    # --- 依語言格式化 ---
    def money(self, n: int) -> str:
        return self("fmt.money", n=f"{n:,}")

    def hm(self, hhmm: str) -> str:
        """'15:30' → zh 「15:30」／en 「3:30 PM」。"""
        h, m = (int(x) for x in hhmm.split(":"))
        if self.lang == "en":
            return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"
        return f"{h:02d}:{m:02d}"

    def iso_hm(self, iso: str) -> str:
        return self.hm(datetime.fromisoformat(iso).strftime("%H:%M"))

    def pick(self, obj: dict, field: str = "name") -> str:
        """菜單欄位本地化：先找 <field>_<code>，沒有就用原欄位（zh_TW 為基準）。"""
        return obj.get(f"{field}_{self.lang}") or obj.get(field, "")


# --- 指令別名 ---
def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").casefold()
    return re.sub(r"\s+", " ", t).strip(_EDGE_PUNCT)


@lru_cache(maxsize=1)
def _alias_index() -> dict[str, tuple[str, str]]:
    """normalize 後的別名 → (類別, 值)。類別 intent／lang。"""
    idx: dict[str, tuple[str, str]] = {}
    for code, cat in catalogs().items():
        for key, val in cat.items():
            if not (key.startswith("alias.") and not key.startswith("alias.st.") and isinstance(val, list)):
                continue
            kind, name = ("lang", code) if key == "alias.switch" else ("intent", key[6:])
            for a in val:
                idx.setdefault(normalize(a), (kind, name))
    return idx


def match_alias(text: str) -> tuple[str, str] | None:
    """整句比對（不是子字串），所以「我想 menu 一下」「what is the menu of the day」這類閒聊不會被誤判。"""
    return _alias_index().get(normalize(text))


@lru_cache(maxsize=1)
def staff_command_re() -> tuple[re.Pattern, dict[str, str]]:
    """店員指令（動詞＋訂單編號）。動詞別名來自 alias.st.<status>。"""
    verbs: dict[str, str] = {}
    for cat in catalogs().values():
        for key, val in cat.items():
            if key.startswith("alias.st.") and isinstance(val, list):
                for a in val:
                    verbs.setdefault(normalize(a), key[9:])
    alts = "|".join(re.escape(v) for v in sorted(verbs, key=len, reverse=True))
    return re.compile(rf"^({alts})\s*#?\s*([0-9\-]{{1,10}})$"), verbs


def match_staff_command(text: str) -> tuple[str, str] | None:
    """回傳 (新狀態, 訂單編號原文)；不是店員指令回 None。"""
    rx, verbs = staff_command_re()
    m = rx.match(normalize(text))
    return (verbs[m.group(1)], m.group(2)) if m else None
