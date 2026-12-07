"""點餐流程：看菜單 → 選規格 → 購物車 → 取餐時間/備註 → 送出 → 店員改狀態 → 通知客人。

handle(user_id, kind, data) 回傳要 reply 給該使用者的訊息；通知（push）由 line 物件送出。
所有金額都在伺服器端用 Menu.price_cart 重算，客戶端 postback 裡的數字只拿來比對、不拿來計價。
文案全在 locales/*.json；回覆語言依每位使用者的偏好（見 README「雙語支援」）。
"""
from __future__ import annotations

import logging
import re
import threading
import unicodedata
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import parse_qs

from . import flex as fx
from .config import now_taipei, staff_ids
from .i18n import LangSettings, Tr, catalogs, detect_lang, match_alias, match_staff_command, normalize
from .llm import Classifier, Result
from .menu import MAX_LINES, MAX_QTY, Menu, MenuError, render_error
from .store import ACTIVE, TRANSITIONS, OrderStore

log = logging.getLogger("linebot_ordering.flow")

NOTE_MAX = 100
CHECKOUT_STAGES = ("pickup", "note", "confirm")
MAX_PENDING_PER_USER = 3  # 每人同時待處理訂單上限
MAX_ORDERS_PER_HOUR = 10  # 每人每小時送單上限（含已取消，防「下單→取消」洗版）
_TIME = re.compile(r"(\d{1,2})(?::?(\d{2}))?\s*(am|pm)?")


def clean_note(s: str) -> str:
    """備註壓成單行純文字：所有控制／格式字元與行、段分隔符轉空白或移除，連續空白合併（避免偽造店員畫面）。"""
    out = []
    for c in s:
        cat = unicodedata.category(c)
        if cat in ("Zs", "Zl", "Zp") or c in "\t\r\n" or (cat == "Cc"):
            out.append(" ")
        elif not cat.startswith("C"):  # 去掉 Cf（零寬、bidi）、Co、Cn、Cs
            out.append(c)
    return " ".join("".join(out).split())[:NOTE_MAX]


def parse_pickup_time(t: str) -> tuple[int, int] | None:
    """「15:30」「1530」「3:30pm」「3 PM」→ (時, 分)；看不懂回 None。只有小時又沒寫 am/pm 的「15」視為不明確。"""
    m = _TIME.fullmatch(normalize(t))
    if not m or (m[2] is None and not m[3]):
        return None
    h, mi = int(m[1]), int(m[2] or 0)
    if m[3]:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if m[3] == "pm" else 0)
    return (h, mi) if h <= 23 and mi <= 59 else None


class Flow:
    def __init__(self, menu: Menu, store: OrderStore, line, staff: Callable[[], frozenset[str]] | frozenset[str] = staff_ids,
                 clock: Callable[[], datetime] = now_taipei, lang: LangSettings | None = None,
                 llm: Classifier | None = None):
        self.menu, self.store, self.line, self.clock = menu, store, line, clock
        self.lang = lang or LangSettings.from_env()
        self.llm = llm  # None = 不啟用「聽不懂才問語言模型」（預設）
        self._staff = staff if callable(staff) else (lambda: staff)
        # shortcut: 行程內單一鎖，保證同一使用者的 讀-改-寫 不交錯；多實例部署需改成資料庫層的樂觀鎖
        self._lock = threading.Lock()

    def is_staff(self, uid: str) -> bool:
        return uid in self._staff()

    # ------------------------------------------------------------ 語言
    def _tr(self, s: dict) -> Tr:
        """關閉自動偵測 → 固定店家預設語言；否則用這位使用者記住的偏好。"""
        d = self.lang.default
        return Tr(s.get("lang", d) if self.lang.auto_detect else d, d)

    def _tr_uid(self, uid: str) -> Tr:  # 推播時用收件人自己的語言
        return self._tr(self.store.get_session(uid))

    def _detect(self, s: dict, text: str) -> None:
        """依這句話更新語言偏好；使用者明確切換過（lang_set）就不再自動改。"""
        if self.lang.auto_detect and not s.get("lang_set"):
            d = detect_lang(text)
            if d in catalogs():
                s["lang"] = d

    def _switch(self, s: dict, code: str) -> list[dict]:
        s["lang"], s["lang_set"] = code, True
        tr = self._tr(s)
        return [fx.text(tr("lang.switched"), self._quick(tr, "menu", "cart"))]

    def _lang_buttons(self) -> list[tuple[str, str]]:
        return [(Tr(c)("lang.name"), fx.pb(a="lang", v=c)) for c in catalogs()] if self.lang.auto_detect else []

    @staticmethod
    def _quick(tr: Tr, *names: str) -> list[tuple[str, str]]:
        return [(tr(f"qr.{n}"), fx.pb(a=n)) for n in names]

    def _unknown(self, tr: Tr) -> list[dict]:
        """看不懂：自動偵測開啟時給「中文一句＋英文一句」與按鈕；固定語言時只給該語言。"""
        if not self.lang.auto_detect:
            return [fx.text(tr("hint.unknown"), self._quick(tr, "menu", "cart", "orders"))]
        order = [self.lang.default] + [c for c in catalogs() if c != self.lang.default]
        say = "\n".join(Tr(c)("hint.unknown") for c in order)
        both = lambda k: " ".join(Tr(c)(k) for c in order)  # noqa: E731
        quick = [(both(f"qr.{n}"), fx.pb(a=n)) for n in ("menu", "cart", "orders")]
        return [fx.text(say, quick + self._lang_buttons())]

    def _help(self, tr: Tr) -> list[dict]:
        return [fx.text(tr("help"), self._quick(tr, "menu", "cart") + self._lang_buttons())]

    # ------------------------------------------------------------ 入口
    def handle(self, uid: str, kind: str, data: str) -> list[dict]:
        hint = None
        if kind == "text" and self.llm and self._rules_fail(uid, data):
            hint = self.llm.classify(uid, data)  # 不持鎖：模型再慢也不會卡住其他客人
        with self._lock:
            session = self.store.get_session(uid)
            tr = self._tr(session)
            try:
                msgs = self._postback(tr, uid, session, data) if kind == "postback" else self._text(uid, session, data, hint)
            except MenuError as e:
                msgs = [fx.text(f"⚠️ {render_error(e, self._tr(session))}")]
            self.store.save_session(uid, session, self.clock())
            return msgs

    def _rules_fail(self, uid: str, raw: str) -> bool:
        """規則（關鍵字／店員指令／結帳中的自由輸入）都接不住這句話 → 才有資格問語言模型。"""
        t = raw.strip()
        if match_staff_command(t) or match_alias(t):
            return False
        return self.store.get_session(uid).get("stage") not in ("pickup", "note")

    # ------------------------------------------------------------ 文字
    def _text(self, uid, s, raw: str, hint: Result | None = None) -> list[dict]:
        t = raw.strip()
        staff_cmd, alias = match_staff_command(t), match_alias(t)
        if alias and alias[0] == "lang" and not self.lang.auto_detect:
            alias = None  # 固定單一語言：不接受切換
        stage = s.get("stage")
        if not (stage in ("pickup", "note") and not (staff_cmd or alias)):  # 取餐時間／備註不拿來判斷語言
            self._detect(s, t)
        if alias and alias[0] == "lang":
            return self._switch(s, alias[1])
        tr = self._tr(s)
        if staff_cmd:
            return self._staff_status(tr, uid, self._order_no(staff_cmd[1]), staff_cmd[0])
        if alias:
            return self._intent(tr, uid, s, alias[1])
        if stage == "pickup":
            return self._set_pickup(tr, s, t)
        if stage == "note":
            return self._set_note(tr, s, clean_note(raw))
        if hint and hint.intent != "unknown":  # 模型只給意圖（白名單），回覆仍走原流程
            if hint.lang in catalogs():
                self._detect_hint(s, hint.lang)
            return self._intent(self._tr(s), uid, s, hint.intent)
        return self._unknown(tr)

    def _detect_hint(self, s: dict, code: str) -> None:
        if self.lang.auto_detect and not s.get("lang_set"):
            s["lang"] = code

    def _intent(self, tr: Tr, uid, s, name: str) -> list[dict]:
        """關鍵字與語言模型共用的入口：名稱必須是下列已知意圖，其他一律當看不懂。"""
        if name == "menu":
            s["stage"] = None
            return self._show_menu(tr)
        if name == "cart":
            return self._show_cart(tr, s)
        if name == "checkout":
            return self._checkout(tr, s)
        if name == "clear":
            self._reset(s)
            return [fx.text(tr("cart.cleared"))]
        if name == "my_orders":
            return self._my_orders(tr, uid)
        if name == "cancel":
            if s.get("stage") in CHECKOUT_STAGES:
                s["stage"] = None
                return [fx.text(tr("checkout.aborted"), self._quick(tr, "cart", "menu"))]
            return self._my_orders(tr, uid, hint=True)
        if name == "confirm":
            total = self.menu.price_cart(s["cart"])[1] if s.get("stage") == "confirm" and s.get("cart") else -1
            return self._confirm(tr, uid, s, total)
        if name == "asap":
            return self._set_pickup(tr, s, "asap")
        if name == "help":
            return self._help(tr)
        if name == "pending":
            return self._staff_list(tr, uid)
        return self._unknown(tr)

    @staticmethod
    def _reset(s: dict) -> None:
        """清購物車與流程狀態，但保留語言偏好。"""
        keep = {k: s[k] for k in ("lang", "lang_set") if k in s}
        s.clear()
        s.update(keep)

    # ------------------------------------------------------------ postback
    def _postback(self, tr: Tr, uid, s, data: str) -> list[dict]:
        try:
            if len(data) > 300:  # LINE postback data 上限 300 字；超過必為偽造
                raise ValueError
            q = {k: v[0] for k, v in parse_qs(data, max_num_fields=10).items()}
        except ValueError:
            return [fx.text(tr("draft.bad_option"), self._quick(tr, "menu", "cart"))]
        a = q.get("a", "")
        if a == "menu":
            s["stage"] = None
            return self._show_menu(tr)
        if a == "cat":
            c = fx.item_carousel(tr, self.menu, self._int(q.get("c")))
            return [c] if c else [fx.text(tr("menu.cat_missing"))]
        if a == "cart":
            s["stage"] = None
            return self._show_cart(tr, s)
        if a == "clear":
            self._reset(s)
            return [fx.text(tr("cart.cleared"))]
        if a == "lang":
            return self._switch(s, q["v"]) if self.lang.auto_detect and q.get("v") in catalogs() else self._help(tr)
        if a == "pick":
            return self._start_draft(tr, s, q.get("i", ""))
        if a in ("set", "tp", "tpdone", "qty"):
            return self._draft_step(tr, s, a, q)
        if a in ("inc", "dec", "del"):
            return self._edit_line(tr, s, a, self._int(q.get("n")))
        if a == "checkout":
            return self._checkout(tr, s)
        if a == "pk":
            return self._set_pickup(tr, s, "asap") if q.get("v") == "asap" else [fx.text(tr("pickup.ask"))]
        if a == "nonote":
            return self._set_note(tr, s, "")
        if a == "confirm":
            return self._confirm(tr, uid, s, self._int(q.get("t")))
        if a in ("mine", "orders"):
            return self._my_orders(tr, uid)
        if a == "ccancel":
            return self._customer_cancel(tr, uid, q.get("o", ""))
        if a == "st":
            return self._staff_status(tr, uid, q.get("o", ""), q.get("s", ""))
        return self._help(tr)

    @staticmethod
    def _int(v) -> int:
        try:
            return int(v)
        except (TypeError, ValueError):
            return -1

    # ------------------------------------------------------------ 菜單 / 規格
    def _show_menu(self, tr: Tr) -> list[dict]:
        head = tr("menu.head", shop=self.menu.shop_label(tr), hours=self.menu.hours_text(tr))
        if not self.menu.accepting_orders(self.clock()):
            head += "\n" + tr("menu.closed_note")
        return [fx.text(head), fx.category_carousel(tr, self.menu)]

    def _start_draft(self, tr: Tr, s, item_id: str) -> list[dict]:
        it = self.menu.item(item_id)
        if not it:
            return [fx.text(tr("menu.item_missing"))]
        if it.get("available", True) is False:
            return [fx.text(tr("menu.soldout", name=tr.pick(it)))]
        if len(s.get("cart", [])) >= MAX_LINES:
            return [fx.text(tr("cart.full", n=MAX_LINES))]
        s["draft"] = {"item_id": item_id, "toppings": [], "tp_done": False}
        return self._ask(tr, s)

    def _ask(self, tr: Tr, s) -> list[dict]:
        d = s["draft"]
        it = self.menu.item(d["item_id"])
        name, opts = tr.pick(it), it.get("options", [])
        for key in ("size", "sugar", "ice"):
            if key in opts and not d.get(key):
                q = [(tr.pick(c) + (f" +{tr.money(c['delta'])}" if c.get("delta") else ""), fx.pb(a="set", k=key, v=c["id"]))
                     for c in self.menu.choices(key)]
                return [fx.text(tr("ask.choose", name=name, label=tr(f"opt.{key}")), q)]
        if "toppings" in opts and not d["tp_done"]:
            q = [(("✓" if c["id"] in d["toppings"] else "") + f"{tr.pick(c)} +{tr.money(c['price'])}", fx.pb(a="tp", v=c["id"]))
                 for c in self.menu.choices("toppings")]
            q.append((tr("qr.tp_done"), fx.pb(a="tpdone")))
            return [fx.text(tr("ask.toppings", name=name), q)]
        return [fx.text(tr("ask.qty", name=name), [(str(n), fx.pb(a="qty", v=n)) for n in range(1, 6)])]

    def _draft_step(self, tr: Tr, s, a, q) -> list[dict]:
        d = s.get("draft")
        if not d:
            return [fx.text(tr("draft.expired"), self._quick(tr, "menu"))]
        opts = self.menu.item(d["item_id"]).get("options", [])
        if a == "set":
            k = q.get("k", "")
            if k not in ("size", "sugar", "ice") or k not in opts or not self.menu.choice(k, q.get("v", "")):
                return [fx.text(tr("draft.bad_option"))]
            d[k] = q["v"]
        elif a == "tp":
            if "toppings" not in opts or not self.menu.choice("toppings", q.get("v", "")):
                return [fx.text(tr("draft.bad_topping"))]
            d["toppings"] = sorted(set(d["toppings"]) ^ {q["v"]})
        elif a == "tpdone":
            d["tp_done"] = True
        else:  # qty
            qty = self._int(q.get("v"))
            if not 1 <= qty <= MAX_QTY:
                return [fx.text(tr("draft.bad_qty"))]
            return self._commit_draft(tr, s, {**d, "qty": qty})
        return self._ask(tr, s)

    def _commit_draft(self, tr: Tr, s, line) -> list[dict]:
        line = {k: line.get(k) for k in ("item_id", "size", "sugar", "ice", "toppings", "qty")}
        self.menu.price_line(line)  # 驗證（不合法會丟 MenuError）
        cart = s.setdefault("cart", [])
        same = next((l for l in cart if {k: v for k, v in l.items() if k != "qty"} == {k: v for k, v in line.items() if k != "qty"}), None)
        if same:
            if same["qty"] + line["qty"] > MAX_QTY:
                raise MenuError(tr("cart.max_qty", n=MAX_QTY))
            same["qty"] += line["qty"]
        else:
            cart.append(line)
        s["draft"] = None
        return [fx.text(tr("cart.added"))] + self._show_cart(tr, s)

    # ------------------------------------------------------------ 購物車
    def _priced(self, s) -> tuple[list[dict], int]:
        """重算價格；菜單改版導致失效的品項會被移出購物車。"""
        good, priced = [], []
        for l in s.get("cart", []):
            try:
                priced.append(self.menu.price_line(l))
                good.append(l)
            except MenuError:
                pass
        s["cart"] = good
        return priced, sum(p["total"] for p in priced)

    def _show_cart(self, tr: Tr, s) -> list[dict]:
        priced, total = self._priced(s)
        if not priced:
            return [fx.text(tr("cart.empty"), self._quick(tr, "menu"))]
        return [fx.cart_flex(tr, priced, total)]

    def _edit_line(self, tr: Tr, s, a, n) -> list[dict]:
        cart = s.get("cart", [])
        if not 0 <= n < len(cart):
            return self._show_cart(tr, s)
        if a == "del" or (a == "dec" and cart[n]["qty"] <= 1):
            cart.pop(n)
        else:
            cart[n]["qty"] = min(MAX_QTY, cart[n]["qty"] + (1 if a == "inc" else -1))
        s["stage"] = None
        return self._show_cart(tr, s)

    # ------------------------------------------------------------ 結帳
    def _closed_msg(self, tr: Tr) -> list[dict]:
        return [fx.text(tr("checkout.closed", hours=self.menu.hours_text(tr)))]

    def _checkout(self, tr: Tr, s) -> list[dict]:
        priced, _ = self._priced(s)
        if not priced:
            return self._show_cart(tr, s)
        if not self.menu.accepting_orders(self.clock()):
            return self._closed_msg(tr)
        s["stage"] = "pickup"
        s.pop("pickup", None)
        return [fx.text(tr("checkout.ask_pickup", n=self.menu.prep_minutes()), self._quick(tr, "asap"))]

    def _set_pickup(self, tr: Tr, s, t: str) -> list[dict]:
        asap = [(tr("qr.asap"), fx.pb(a="pk", v="asap"))]
        if s.get("stage") != "pickup":
            return [fx.text(tr("checkout.need_cart"), self._quick(tr, "cart"))]
        now = self.clock()
        if not self.menu.accepting_orders(now):
            return self._closed_msg(tr)
        if t == "asap":
            pickup = (now + timedelta(minutes=self.menu.prep_minutes())).replace(second=0, microsecond=0) + timedelta(minutes=1)
        else:
            hm = parse_pickup_time(t)
            if not hm:
                return [fx.text(tr("pickup.bad_format"), asap)]
            pickup = now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
        err = self.menu.pickup_valid(now, pickup, tr)
        if err:
            return [fx.text(tr("pickup.retry", err=err), asap)]
        s["pickup"], s["stage"] = pickup.isoformat(), "note"
        return [fx.text(tr("pickup.ask_note", time=tr.iso_hm(s["pickup"]), n=NOTE_MAX), self._quick(tr, "nonote"))]

    def _set_note(self, tr: Tr, s, note: str) -> list[dict]:
        if s.get("stage") != "note":
            return [fx.text(tr("checkout.need_cart"), self._quick(tr, "cart"))]
        priced, total = self._priced(s)
        if not priced:
            return self._show_cart(tr, s)
        s["note"], s["stage"] = note, "confirm"
        return [fx.confirm_flex(tr, priced, total, tr.iso_hm(s["pickup"]), note)]

    def _confirm(self, tr: Tr, uid, s, client_total: int) -> list[dict]:
        if s.get("stage") != "confirm" or not s.get("cart"):
            return [fx.text(tr("confirm.nothing"), self._quick(tr, "orders"))]
        now = self.clock()
        if not self.menu.accepting_orders(now):
            return self._closed_msg(tr)
        err = self.menu.pickup_valid(now, datetime.fromisoformat(s["pickup"]), tr)
        if err:
            s["stage"] = "pickup"
            return [fx.text(tr("pickup.retry_time", err=err), self._quick(tr, "asap"))]
        priced, total = self.menu.price_cart(s["cart"])  # 伺服器端重算
        recent = self.store.list_orders(ACTIVE + ("done", "cancelled"), user_id=uid, limit=MAX_ORDERS_PER_HOUR)
        since = (now - timedelta(hours=1)).isoformat()
        if (sum(o["status"] == "pending" for o in self.store.list_orders(("pending",), user_id=uid, limit=MAX_PENDING_PER_USER))
                >= MAX_PENDING_PER_USER
                or sum(o["created_at"] >= since for o in recent) >= MAX_ORDERS_PER_HOUR):
            return [fx.text(tr("order.too_many", n=MAX_PENDING_PER_USER), self._quick(tr, "orders"))]
        if client_total != total:  # 按鈕上的金額與現在不符（菜單異動/舊訊息）→ 要求重新確認
            return [fx.text(tr("confirm.changed")), fx.confirm_flex(tr, priced, total, tr.iso_hm(s["pickup"]), s.get("note", ""))]
        order = self.store.create_order(uid, priced, total, s["pickup"], s.get("note", ""), now)
        self._reset(s)  # 清購物車 → 重複按「確認送出」只會看到「沒有待確認的訂單」
        try:
            self._notify_staff(order)
        except Exception:  # 推播層任何意外都不能讓已建立的訂單被重送再建一次
            log.exception("通知店員時發生例外（訂單 %s 已建立）", order["order_no"])
        return [fx.text(tr("order.sent", no=order["order_no"])), fx.customer_order_flex(tr, order)]

    def _notify_staff(self, order: dict) -> None:
        for sid in self._staff():
            t = self._tr_uid(sid)
            if not self.line.push(sid, [fx.text(t("staff.new_order", no=order["order_no"])), fx.staff_order_flex(t, order)]):
                log.warning("通知店員失敗（訂單 %s 已建立）", order["order_no"])

    # ------------------------------------------------------------ 訂單查詢 / 取消
    def _my_orders(self, tr: Tr, uid, hint: bool = False) -> list[dict]:
        rows = self.store.list_orders(ACTIVE + ("done", "cancelled"), user_id=uid, limit=3)
        if not rows:
            return [fx.text(tr("order.none"), self._quick(tr, "menu"))]
        return ([fx.text(tr("order.mine_hint"))] if hint else []) + [fx.customer_order_flex(tr, o) for o in rows]

    def _customer_cancel(self, tr: Tr, uid, order_no) -> list[dict]:
        o = self.store.get_order(order_no)
        if not o or o["user_id"] != uid:
            return [fx.text(tr("order.not_found"))]
        if not self.store.set_status(order_no, "pending", "cancelled", self.clock()):
            cur = self.store.get_order(order_no)["status"]
            return [fx.text(tr("order.cant_cancel", no=order_no, status=tr(f"status.{cur}")))]
        for sid in self._staff():
            self.line.push(sid, [fx.text(self._tr_uid(sid)("staff.cust_cancelled", no=order_no))])
        return [fx.text(tr("order.cancelled", no=order_no))]

    # ------------------------------------------------------------ 店員
    def _order_no(self, raw: str) -> str:
        raw = raw.strip().lstrip("#")
        if raw.isdigit() and len(raw) <= 3:  # 只打流水號 → 視為今日
            return f"{self.clock():%y%m%d}-{int(raw):03d}"
        return raw

    def _staff_list(self, tr: Tr, uid) -> list[dict]:
        if not self.is_staff(uid):
            return [fx.text(tr("staff.only"))]
        rows = self.store.list_orders(ACTIVE, limit=10)
        return [fx.staff_order_flex(tr, o) for o in rows[:5]] or [fx.text(tr("staff.none_pending"))]

    def _staff_status(self, tr: Tr, uid, order_no, new) -> list[dict]:
        if not self.is_staff(uid):  # 每次都驗證，不信任按鈕來源
            return [fx.text(tr("staff.only"))]
        o = self.store.get_order(order_no)
        if not o or new not in TRANSITIONS:
            return [fx.text(tr("staff.bad_order"))]
        label = lambda st: tr(f"status.{st}")  # noqa: E731
        if o["status"] == new:
            return [fx.text(tr("staff.same", no=order_no, status=label(new)))]
        if new not in TRANSITIONS[o["status"]] or not self.store.set_status(order_no, o["status"], new, self.clock()):
            cur = self.store.get_order(order_no)["status"]
            return [fx.text(tr("staff.bad_transition", no=order_no, cur=label(cur), new=label(new)))]
        o = self.store.get_order(order_no)
        ct = self._tr_uid(o["user_id"])  # 通知用「客人」的語言
        ok = self.line.push(o["user_id"], [fx.text(ct(f"notify.{new}", no=order_no, time=ct.iso_hm(o["pickup_at"])))])
        result = tr("staff.notified" if ok else "staff.notify_failed")
        return [fx.text(tr("staff.updated", no=order_no, status=label(new), result=result)), fx.staff_order_flex(tr, o)]
