"""LINE Flex Message / 文字訊息產生器（純函式，回傳可直接送給 LINE 的 dict）。
postback data 一律用 urlencode 的 key=value，長度遠低於 LINE 的 300 字上限。"""
from __future__ import annotations

from urllib.parse import urlencode

from .menu import Menu
from .store import STATUS_LABEL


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


def money(n: int) -> str:
    return f"${n:,}"


def category_carousel(menu: Menu) -> dict:
    bubbles = [{"type": "bubble", "size": "micro",
                "body": {"type": "box", "layout": "vertical", "contents": [
                    _t(c, weight="bold", size="lg"),
                    _t(f"{sum(1 for i in menu.items if i['category'] == c)} 項", size="sm", color="#888888")]},
                "footer": {"type": "box", "layout": "vertical",
                           "contents": [_btn("看品項", pb(a="cat", c=idx), "primary")]}}
               for idx, c in enumerate(menu.categories())]
    return flex(f"{menu.shop_name} 菜單", {"type": "carousel", "contents": bubbles[:12]})


def item_carousel(menu: Menu, cat_idx: int) -> dict | None:
    cats = menu.categories()
    if not 0 <= cat_idx < len(cats):
        return None
    bubbles = []
    for it in (i for i in menu.items if i["category"] == cats[cat_idx]):
        sold_out = it.get("available", True) is False
        body = [_t(it["name"], weight="bold", size="lg"), _t(money(it["price"]) + " 起", color="#c0392b")]
        if it.get("desc"):
            body.append(_t(it["desc"], size="sm", color="#888888"))
        btn = _btn("已售完", pb(a="menu"), "secondary") if sold_out else _btn("加入購物車", pb(a="pick", i=it["id"]), "primary")
        bubbles.append({"type": "bubble", "size": "micro",
                        "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
                        "footer": {"type": "box", "layout": "vertical", "contents": [btn]}})
    return flex(f"{cats[cat_idx]}菜單", {"type": "carousel", "contents": bubbles})


def cart_flex(priced: list[dict], total: int, note: str = "") -> dict:
    rows: list[dict] = []
    for n, p in enumerate(priced):
        rows.append({"type": "box", "layout": "vertical", "spacing": "xs", "margin": "md", "contents": [
            _t(f"{p['name']} ×{p['qty']}　{money(p['total'])}", weight="bold"),
            *([_t(p["spec"], size="xs", color="#888888")] if p["spec"] else []),
            {"type": "box", "layout": "horizontal", "contents": [
                _btn("－", pb(a="dec", n=n)), _btn("＋", pb(a="inc", n=n)), _btn("刪除", pb(a="del", n=n))]}]})
    body = [_t("購物車", weight="bold", size="lg"), *rows, {"type": "separator", "margin": "md"},
            _t(f"合計 {money(total)}", weight="bold", margin="md")]
    return flex(f"購物車 合計 {money(total)}", {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            _btn("結帳（填取餐時間）", pb(a="checkout"), "primary"), _btn("繼續點餐", pb(a="menu")),
            _btn("清空購物車", pb(a="clear"))]}})


def confirm_flex(priced: list[dict], total: int, pickup_text: str, note: str) -> dict:
    lines = [_t(f"{p['name']}{'（' + p['spec'] + '）' if p['spec'] else ''} ×{p['qty']}　{money(p['total'])}", size="sm") for p in priced]
    body = [_t("請確認訂單", weight="bold", size="lg"), *lines, {"type": "separator", "margin": "md"},
            _t(f"取餐時間：{pickup_text}", margin="md"), _t(f"備註：{note or '（無）'}"),
            _t(f"合計 {money(total)}（現場付款）", weight="bold")]
    return flex(f"確認訂單 合計 {money(total)}", {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            _btn("確認送出", pb(a="confirm", t=total), "primary"), _btn("返回購物車", pb(a="cart"))]}})


def order_summary(o: dict) -> str:
    items = "\n".join(f"・{i['name']}{'（' + i['spec'] + '）' if i['spec'] else ''} ×{i['qty']}　{money(i['total'])}" for i in o["items"])
    return (f"訂單 {o['order_no']}｜{STATUS_LABEL[o['status']]}\n{items}\n合計 {money(o['total'])}\n"
            f"取餐：{o['pickup_at'][11:16]}\n備註：{o['note'] or '（無）'}")


def staff_order_flex(o: dict) -> dict:
    """推給店員：訂單內容 + 狀態按鈕（按鈕只是方便，伺服器仍會驗證店員身分與狀態轉換）。"""
    from .store import TRANSITIONS
    btns = [_btn(STATUS_LABEL[s], pb(a="st", o=o["order_no"], s=s), "primary" if s != "cancelled" else "secondary",
                 "#c0392b" if s == "cancelled" else None) for s in sorted(TRANSITIONS[o["status"]], key=lambda s: s == "cancelled")]
    footer = {"type": "box", "layout": "vertical", "spacing": "sm", "contents": btns} if btns else None
    bubble = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": [_t(order_summary(o))]}}
    if footer:
        bubble["footer"] = footer
    return flex(f"訂單 {o['order_no']} {STATUS_LABEL[o['status']]}", bubble)


def customer_order_flex(o: dict) -> dict:
    bubble = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": [_t(order_summary(o))]}}
    if o["status"] == "pending":  # 只有店家尚未開始製作時，客人可自行取消
        bubble["footer"] = {"type": "box", "layout": "vertical", "contents": [_btn("取消訂單", pb(a="ccancel", o=o["order_no"]))]}
    return flex(f"訂單 {o['order_no']} {STATUS_LABEL[o['status']]}", bubble)
