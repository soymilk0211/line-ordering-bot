"""LINE Flex Message / 文字訊息產生器（純函式，回傳可直接送給 LINE 的 dict）。
文案全部來自語言檔：每個函式第一個參數 tr 是綁定語言的翻譯器（i18n.Tr）。
postback data 一律用 urlencode 的 key=value，長度遠低於 LINE 的 300 字上限，且與語言無關。"""
from __future__ import annotations

from urllib.parse import urlencode

from .i18n import Tr
from .menu import Menu
from .store import TRANSITIONS


def pb(**kw) -> str:
    return urlencode(kw)


def text(t: str, quick: list[tuple[str, str]] | None = None) -> dict:
    """quick = [(label, postback_data)]；LINE 上限 13 個，label ≤ 20 字。"""
    m: dict = {"type": "text", "text": t[:5000]}
    if quick:
        m["quickReply"] = {"items": [
            {"type": "action", "action": {"type": "postback", "label": lb[:20], "data": d, "displayText": lb[:20]}}
            for lb, d in quick[:13]]}
    return m


def _btn(label: str, data: str, style: str = "secondary", color: str | None = None) -> dict:
    b = {"type": "button", "style": style, "height": "sm",
         "action": {"type": "postback", "label": label[:20], "data": data}}
    if color:
        b["color"] = color
    return b


def _t(s: str, **kw) -> dict:
    return {"type": "text", "text": s, "wrap": True, **kw}


def flex(alt: str, contents: dict) -> dict:
    return {"type": "flex", "altText": alt[:400], "contents": contents}


def category_carousel(tr: Tr, menu: Menu) -> dict:
    bubbles = [{"type": "bubble", "size": "micro",
                "body": {"type": "box", "layout": "vertical", "contents": [
                    _t(menu.cat_label(c, tr), weight="bold", size="lg"),
                    _t(tr("menu.count", n=sum(1 for i in menu.items if i["category"] == c)), size="sm", color="#888888")]},
                "footer": {"type": "box", "layout": "vertical",
                           "contents": [_btn(tr("btn.view"), pb(a="cat", c=idx), "primary")]}}
               for idx, c in enumerate(menu.categories())]
    return flex(tr("menu.alt", shop=menu.shop_label(tr)), {"type": "carousel", "contents": bubbles[:12]})


def item_carousel(tr: Tr, menu: Menu, cat_idx: int) -> dict | None:
    cats = menu.categories()
    if not 0 <= cat_idx < len(cats):
        return None
    bubbles = []
    for it in (i for i in menu.items if i["category"] == cats[cat_idx]):
        sold_out = it.get("available", True) is False
        body = [_t(tr.pick(it), weight="bold", size="lg"), _t(tr("menu.from", price=tr.money(it["price"])), color="#c0392b")]
        if tr.pick(it, "desc"):
            body.append(_t(tr.pick(it, "desc"), size="sm", color="#888888"))
        btn = (_btn(tr("btn.soldout"), pb(a="menu"), "secondary") if sold_out
               else _btn(tr("btn.add"), pb(a="pick", i=it["id"]), "primary"))
        bubbles.append({"type": "bubble", "size": "micro",
                        "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
                        "footer": {"type": "box", "layout": "vertical", "contents": [btn]}})
    return flex(tr("menu.cat_alt", cat=menu.cat_label(cats[cat_idx], tr)), {"type": "carousel", "contents": bubbles})


def _spec(tr: Tr, p: dict) -> str:
    return p.get(f"spec_{tr.lang}") or p["spec"]


def _name(tr: Tr, p: dict) -> str:
    return tr.pick(p)


def cart_flex(tr: Tr, priced: list[dict], total: int) -> dict:
    rows: list[dict] = []
    for n, p in enumerate(priced):
        rows.append({"type": "box", "layout": "vertical", "spacing": "xs", "margin": "md", "contents": [
            _t(f"{_name(tr, p)} ×{p['qty']}　{tr.money(p['total'])}", weight="bold"),
            *([_t(_spec(tr, p), size="xs", color="#888888")] if p["spec"] else []),
            {"type": "box", "layout": "horizontal", "contents": [
                _btn("－", pb(a="dec", n=n)), _btn("＋", pb(a="inc", n=n)), _btn(tr("btn.remove"), pb(a="del", n=n))]}]})
    body = [_t(tr("cart.title"), weight="bold", size="lg"), *rows, {"type": "separator", "margin": "md"},
            _t(tr("cart.total", total=tr.money(total)), weight="bold", margin="md")]
    return flex(tr("cart.alt", total=tr.money(total)), {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            _btn(tr("btn.checkout"), pb(a="checkout"), "primary"), _btn(tr("btn.keep"), pb(a="menu")),
            _btn(tr("btn.clear"), pb(a="clear"))]}})


def _line_text(tr: Tr, p: dict) -> str:
    spec = _spec(tr, p)
    return f"{_name(tr, p)}{'（' + spec + '）' if spec else ''} ×{p['qty']}"


def confirm_flex(tr: Tr, priced: list[dict], total: int, pickup_text: str, note: str) -> dict:
    lines = [_t(f"{_line_text(tr, p)}　{tr.money(p['total'])}", size="sm") for p in priced]
    body = [_t(tr("confirm.title"), weight="bold", size="lg"), *lines, {"type": "separator", "margin": "md"},
            _t(tr("confirm.pickup", time=pickup_text), margin="md"), _t(tr("confirm.note", note=note or tr("note.none"))),
            _t(tr("confirm.total", total=tr.money(total)), weight="bold")]
    return flex(tr("confirm.alt", total=tr.money(total)), {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            _btn(tr("btn.confirm"), pb(a="confirm", t=total), "primary"), _btn(tr("btn.back"), pb(a="cart"))]}})


def order_summary(tr: Tr, o: dict) -> str:
    items = "\n".join(f"・{_line_text(tr, i)}　{tr.money(i['total'])}" for i in o["items"])
    return tr("order.summary", no=o["order_no"], status=tr(f"status.{o['status']}"), items=items,
              total=tr.money(o["total"]), time=tr.iso_hm(o["pickup_at"]), note=o["note"] or tr("note.none"))


def staff_order_flex(tr: Tr, o: dict) -> dict:
    """推給店員：訂單內容 + 狀態按鈕（按鈕只是方便，伺服器仍會驗證店員身分與狀態轉換）。"""
    btns = [_btn(tr(f"status.{s}"), pb(a="st", o=o["order_no"], s=s), "primary" if s != "cancelled" else "secondary",
                 "#c0392b" if s == "cancelled" else None) for s in sorted(TRANSITIONS[o["status"]], key=lambda s: s == "cancelled")]
    bubble = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": [_t(order_summary(tr, o))]}}
    if btns:
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm", "contents": btns}
    return flex(tr("order.alt", no=o["order_no"], status=tr(f"status.{o['status']}")), bubble)


def customer_order_flex(tr: Tr, o: dict) -> dict:
    bubble = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": [_t(order_summary(tr, o))]}}
    if o["status"] == "pending":  # 只有店家尚未開始製作時，客人可自行取消
        bubble["footer"] = {"type": "box", "layout": "vertical", "contents": [_btn(tr("btn.cancel_order"), pb(a="ccancel", o=o["order_no"]))]}
    return flex(tr("order.alt", no=o["order_no"], status=tr(f"status.{o['status']}")), bubble)
