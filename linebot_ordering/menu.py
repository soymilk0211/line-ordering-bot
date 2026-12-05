"""菜單載入、驗證與伺服器端價格計算（金額一律整數元）。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path

MAX_QTY = 20
MAX_LINES = 15
OPTION_KEYS = ("size", "sugar", "ice", "toppings")


class MenuError(ValueError):
    """菜單檔或購物車項目不合法。"""


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


@dataclass
class Menu:
    raw: dict

    @classmethod
    def load(cls, path: str | Path) -> "Menu":
        m = cls(json.loads(Path(path).read_text(encoding="utf-8")))
        m.validate()
        return m

    # --- 驗證（載入時就擋掉壞菜單，避免上線才發現）---
    def validate(self) -> None:
        r = self.raw
        ids = [i.get("id") for i in r.get("items", [])]
        if not ids or len(ids) != len(set(ids)):
            raise MenuError("items 不可為空且 id 不可重複")
        for cat in {i.get("category") for i in r["items"]}:
            if sum(1 for i in r["items"] if i.get("category") == cat) > 12:
                raise MenuError(f"分類「{cat}」超過 12 項（LINE Flex carousel 上限），請拆分類")
        for i in r["items"]:
            if not isinstance(i.get("price"), int) or isinstance(i["price"], bool) or i["price"] < 0:
                raise MenuError(f"{i['id']} price 必須是非負整數")
            if not i.get("name") or not i.get("category"):
                raise MenuError(f"{i['id']} 缺 name/category")
            bad = set(i.get("options", [])) - set(OPTION_KEYS)
            if bad:
                raise MenuError(f"{i['id']} 未知 options：{bad}")
        for key in ("sizes", "sugar_levels", "ice_levels", "toppings"):
            lst = r.get(key, [])
            if len({x["id"] for x in lst}) != len(lst):
                raise MenuError(f"{key} id 重複")
            for x in lst:
                v = x.get("delta", x.get("price", 0))
                if not isinstance(v, int) or isinstance(v, bool):
                    raise MenuError(f"{key}.{x['id']} 金額必須是整數")
        # 有 size/sugar/ice/toppings 選項的品項，對應清單必須存在
        need = {"size": "sizes", "sugar": "sugar_levels", "ice": "ice_levels", "toppings": "toppings"}
        for i in r["items"]:
            for o in i.get("options", []):
                if not r.get(need[o]):
                    raise MenuError(f"{i['id']} 啟用 {o} 但 {need[o]} 為空")
        b = r.get("business", {})
        if _hm(b.get("open", "10:00")) >= _hm(b.get("close", "21:00")):
            raise MenuError("business.open 必須早於 close")

    # --- 查詢 ---
    @property
    def shop_name(self) -> str:
        return self.raw.get("shop_name", "本店")

    @property
    def items(self) -> list[dict]:
        return self.raw["items"]

    def item(self, item_id: str) -> dict | None:
        return next((i for i in self.items if i["id"] == item_id), None)

    def categories(self) -> list[str]:
        return list(dict.fromkeys(i["category"] for i in self.items))

    def choices(self, key: str) -> list[dict]:
        return self.raw.get({"size": "sizes", "sugar": "sugar_levels", "ice": "ice_levels", "toppings": "toppings"}[key], [])

    def choice(self, key: str, cid: str) -> dict | None:
        return next((c for c in self.choices(key) if c["id"] == cid), None)

    # --- 價格（唯一的計價入口；客戶端送來的任何金額都不採用）---
    def price_line(self, line: dict) -> dict:
        """line = {item_id, size, sugar, ice, toppings[], qty}；回傳含 name/spec/unit/total 的快照。"""
        it = self.item(line.get("item_id", ""))
        if not it:
            raise MenuError("品項不存在")
        if it.get("available", True) is False:
            raise MenuError(f"{it['name']} 目前已售完")
        qty = line.get("qty")
        if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QTY:
            raise MenuError(f"數量須為 1～{MAX_QTY}")
        opts = set(it.get("options", []))
        unit, spec = it["price"], []
        for key in ("size", "sugar", "ice"):
            val = line.get(key)
            if key not in opts:
                if val:
                    raise MenuError(f"{it['name']} 不提供此選項")
                continue
            c = self.choice(key, val or "")
            if not c:
                raise MenuError(f"{it['name']} 缺少或無效的{ {'size':'尺寸','sugar':'甜度','ice':'冰塊'}[key] }")
            unit += c.get("delta", 0)
            spec.append(c["name"])
        tops = line.get("toppings") or []
        if tops and "toppings" not in opts:
            raise MenuError(f"{it['name']} 不能加料")
        if len(set(tops)) != len(tops):
            raise MenuError("加料重複")
        for t in sorted(tops):
            c = self.choice("toppings", t)
            if not c:
                raise MenuError("無效的加料")
            unit += c["price"]
            spec.append("+" + c["name"])
        return {"item_id": it["id"], "name": it["name"], "spec": "/".join(spec), "qty": qty,
                "unit": unit, "total": unit * qty}

    def price_cart(self, lines: list[dict]) -> tuple[list[dict], int]:
        if not lines:
            raise MenuError("購物車是空的")
        priced = [self.price_line(l) for l in lines]
        return priced, sum(p["total"] for p in priced)

    # --- 營業時間 ---
    def _biz(self) -> dict:
        return self.raw.get("business", {})

    def prep_minutes(self) -> int:
        return int(self._biz().get("prep_minutes", 15))

    def hours_text(self) -> str:
        b = self._biz()
        return f"{b.get('open', '10:00')}–{b.get('close', '21:00')}"

    def _window(self, day: datetime) -> tuple[datetime, datetime] | None:
        b = self._biz()
        if day.weekday() in b.get("closed_weekdays", []):
            return None
        o, c = _hm(b.get("open", "10:00")), _hm(b.get("close", "21:00"))
        return day.replace(hour=o.hour, minute=o.minute, second=0, microsecond=0), \
            day.replace(hour=c.hour, minute=c.minute, second=0, microsecond=0)

    def accepting_orders(self, now: datetime) -> bool:
        w = self._window(now)
        if not w:
            return False
        last = int(self._biz().get("last_order_minutes_before_close", 0))
        return w[0] <= now <= w[1] - timedelta(minutes=last)

    def pickup_valid(self, now: datetime, pickup: datetime) -> str | None:
        """回傳錯誤訊息；None 表示可接受。取餐時間限當日、營業時間內、至少備餐時間之後。"""
        if pickup.date() != now.date():
            return "僅接受今日取餐"
        if pickup < now + timedelta(minutes=self.prep_minutes()):
            return f"取餐時間至少需在 {self.prep_minutes()} 分鐘之後"
        w = self._window(now)
        if not w or not (w[0] <= pickup <= w[1]):
            return f"取餐時間須在營業時間 {self.hours_text()} 內"
        return None
