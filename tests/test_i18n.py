import json
import re

import pytest

from linebot_ordering import i18n
from linebot_ordering.flow import Flow, parse_pickup_time
from linebot_ordering.i18n import LangSettings, Tr, catalogs, detect_lang, match_alias, match_staff_command
from linebot_ordering.menu import MenuError, render_error
from tests.conftest import CUST, STAFF, add_item, texts

EN_HINT, ZH_HINT = "Sorry, I didn't catch that", "我還不太懂這句"


def mk(menu, store, line, clock, **kw):
    return Flow(menu, store, line, staff=frozenset({STAFF}), clock=clock, **kw)


def sess(flow, uid=CUST):
    return flow.store.get_session(uid)


# ---------------------------------------------------------------- 語言檔
def test_locale_keys_and_placeholders_aligned():
    cats = catalogs()
    assert {"zh_TW", "en"} <= set(cats)
    base = cats["zh_TW"]
    ph = lambda v: sorted(re.findall(r"\{(\w+)\}", v)) if isinstance(v, str) else None  # noqa: E731
    for code, cat in cats.items():
        assert set(cat) == set(base), f"{code} 與 zh_TW 的 key 不一致：{set(cat) ^ set(base)}"
        for k, v in cat.items():
            assert ph(v) == ph(base[k]), f"{code}:{k} 佔位符與 zh_TW 不同"
            assert (isinstance(v, list)) == (isinstance(base[k], list))
            assert v, f"{code}:{k} 是空的"


def test_missing_key_falls_back_not_crash(monkeypatch):
    monkeypatch.setattr(i18n, "catalogs", lambda: {"zh_TW": {"a": "中", "b": "好{n}"}, "en": {"b": "ok {n}"}})
    en = Tr("en")
    assert en("a") == "中"  # en 缺 → 退回 zh_TW
    assert en("zzz") == "zzz"  # 完全沒有 → 回 key，不丟例外
    assert en("b", n=2) == "ok 2"
    assert en("b") == "ok {n}"  # 缺參數也不爆
    assert Tr("xx")("b", n=1) == "好1"  # 不存在的語言 → 預設


def test_no_hardcoded_cjk_in_reply_code():
    """flow.py／flex.py 的程式碼裡不該寫死中文字串（註解、docstring、log 訊息除外）。"""
    import ast
    import pathlib
    for name in ("flow.py", "flex.py"):
        f = pathlib.Path(i18n.__file__).parent / name
        tree = ast.parse(f.read_text(encoding="utf-8"))
        skip = set()
        for n in ast.walk(tree):
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr):
                skip.add(id(n.body[0].value))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("warning", "info", "error", "exception"):
                skip.update(id(x) for x in ast.walk(n))
        bad = [f"{name}:{n.lineno} {n.value[:20]}" for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip and re.search(r"[\u4e00-\u9fff]", n.value)]
        assert not bad, bad


# ---------------------------------------------------------------- 語言偵測
@pytest.mark.parametrize("text,want", [
    ("我想點餐", "zh_TW"), ("menu", "en"), ("Hello there", "en"), ("我要 milk tea", "zh_TW"),
    ("I want 珍珠奶茶", "zh_TW"), ("", None), ("   ", None), ("👍", None), ("🙂🙂", None), ("123", None), ("15:30", None),
])
def test_detect_lang(text, want):
    assert detect_lang(text) == want


# ---------------------------------------------------------------- 指令辨識
@pytest.mark.parametrize("text,intent", [
    ("menu", "menu"), ("Menu", "menu"), ("  MENU  ", "menu"), ("Menu!", "menu"), ("the menu", "menu"), ("show   menu", "menu"),
    ("order", "menu"), ("菜單", "menu"), ("點餐", "menu"), ("ＭＥＮＵ", "menu"),
    ("cart", "cart"), ("My Cart", "cart"), ("view cart", "cart"), ("購物車", "cart"),
    ("checkout", "checkout"), ("Check Out", "checkout"), ("結帳", "checkout"),
    ("clear cart", "clear"), ("EMPTY CART", "clear"), ("清空購物車", "clear"),
    ("my orders", "my_orders"), ("My Order", "my_orders"), ("order status", "my_orders"), ("status", "my_orders"), ("我的訂單", "my_orders"),
    ("cancel", "cancel"), ("CANCEL", "cancel"), ("never mind", "cancel"),
    ("confirm", "confirm"), ("Place Order", "confirm"), ("help", "help"), ("Help?", "help"), ("說明", "help"),
    ("pending", "pending"), ("待處理", "pending"), ("asap", "asap"), ("盡快", "asap"),
])
def test_alias_variants(text, intent):
    assert match_alias(text) == ("intent", intent)


@pytest.mark.parametrize("text", [
    "what is on the menu today?", "I want a menu please", "cancel my gym membership", "my cart is full of love",
    "order of the phoenix", "今天菜單有什麼好喝的", "我要取消明天的行程", "hello", "thanks", "ok", "", "👍",
])
def test_chat_sentences_not_misread(text):
    assert match_alias(text) is None and match_staff_command(text) is None


@pytest.mark.parametrize("text,want", [
    ("preparing 1", ("preparing", "1")), ("READY #2", ("ready", "2")), ("Done 261207-001", ("done", "261207-001")),
    ("cancel 3", ("cancelled", "3")), ("製作中 1", ("preparing", "1")), ("取消#4", ("cancelled", "4")), ("complete 5", ("done", "5")),
])
def test_staff_command_variants(text, want):
    assert match_staff_command(text) == want


def test_english_staff_commands_work_and_customer_notified_in_own_language(menu, store, line, clock):
    flow = mk(menu, store, line, clock)
    flow.handle(CUST, "text", "hello")  # 客人 → en
    flow.handle(STAFF, "text", "選單")  # 店員 → zh
    place = place_en(flow)
    assert "Order placed" in place
    no = "261207-001"
    out = flow.handle(STAFF, "text", "製作中 1")
    assert "已更新" in texts(out) and "製作中" in texts(out)  # 店員看中文
    assert "is being made" in texts(line.pushes[-1][1])  # 客人收到英文
    flow.handle(STAFF, "text", "ready 1")
    assert f"Order {no} is ready for pickup! Pickup time: 3:30 PM." in texts(line.pushes[-1][1])
    flow.handle(STAFF, "text", "DONE 1")
    assert store.get_order(no)["status"] == "done"
    assert "staff only" in texts(flow.handle(CUST, "text", "done 1"))


def place_en(flow):
    flow.handle(CUST, "text", "menu")
    add_item(flow, CUST, "t01", "a=set&k=size&v=M", "a=set&k=sugar&v=half", "a=set&k=ice&v=less")
    flow.handle(CUST, "text", "checkout")
    flow.handle(CUST, "text", "3:30 PM")
    flow.handle(CUST, "text", "no notes please")
    return texts(flow.handle(CUST, "text", "confirm"))


# ---------------------------------------------------------------- 回覆語言與偏好
def test_replies_follow_user_language_and_are_remembered(flow):
    en = flow.handle(CUST, "text", "Menu")
    assert "Open 10:00 AM–9:00 PM" in texts(en) and "Tea" in texts(en)
    assert sess(flow)["lang"] == "en"
    assert "Your cart is empty" in texts(flow.handle(CUST, "postback", "a=cart"))  # postback 沿用偏好
    zh = flow.handle(CUST, "text", "購物車")
    assert "購物車是空的" in texts(zh) and sess(flow)["lang"] == "zh_TW"
    flow.handle(CUST, "text", "👍")  # 判斷不出語言 → 維持
    assert sess(flow)["lang"] == "zh_TW"
    assert "購物車是空的" in texts(flow.handle(CUST, "postback", "a=cart"))


def test_users_have_separate_preferences(flow):
    flow.handle("U_a", "text", "menu")
    flow.handle("U_b", "text", "菜單")
    assert sess(flow, "U_a")["lang"] == "en" and sess(flow, "U_b")["lang"] == "zh_TW"


def test_explicit_switch_pins_language(flow):
    assert "Switched to English" in texts(flow.handle(CUST, "text", "English"))
    assert "Your cart is empty" in texts(flow.handle(CUST, "text", "購物車"))  # 中文輸入也維持英文
    assert "已切換為中文" in texts(flow.handle(CUST, "text", "中文"))
    assert "購物車是空的" in texts(flow.handle(CUST, "text", "cart"))
    flow.handle(CUST, "postback", "a=lang&v=en")  # 按鈕切換
    assert "Your cart is empty" in texts(flow.handle(CUST, "postback", "a=cart"))
    assert sess(flow)["lang_set"] is True
    flow.handle(CUST, "postback", "a=lang&v=xx")  # 不存在的語言：不改、不爆
    assert sess(flow)["lang"] == "en"


def test_language_survives_clear_and_order(flow):
    flow.handle(CUST, "text", "English")
    add_item(flow, CUST, "t01", "a=set&k=size&v=M", "a=set&k=sugar&v=half", "a=set&k=ice&v=less")
    flow.handle(CUST, "text", "clear cart")
    assert sess(flow).get("lang") == "en" and "cart" not in sess(flow)
    assert "Your cart is empty" in texts(flow.handle(CUST, "text", "cart"))


def test_free_text_in_checkout_does_not_change_language(flow):
    flow.handle(CUST, "text", "菜單")
    add_item(flow, CUST, "t01", "a=set&k=size&v=M", "a=set&k=sugar&v=half", "a=set&k=ice&v=less")
    flow.handle(CUST, "text", "結帳")
    flow.handle(CUST, "text", "15:30")
    flow.handle(CUST, "text", "no ice please, thanks")  # 英文備註
    assert sess(flow)["lang"] == "zh_TW"


def test_auto_detect_off_fixes_language(menu, store, line, clock):
    flow = mk(menu, store, line, clock, lang=LangSettings("zh_TW", False))
    assert "購物車是空的" in texts(flow.handle(CUST, "text", "cart"))  # 英文指令照樣認得，但回覆固定中文
    r = flow.handle(CUST, "text", "English")  # 不接受切換 → 看不懂（單一語言提示）
    assert ZH_HINT in texts(r) and EN_HINT not in texts(r)
    assert not any(i["action"]["data"].startswith("a=lang") for i in r[0]["quickReply"]["items"])
    flow.handle(CUST, "postback", "a=lang&v=en")
    assert "購物車是空的" in texts(flow.handle(CUST, "postback", "a=cart"))
    assert "lang" not in sess(flow)


def test_fixed_english_store(menu, store, line, clock):
    flow = mk(menu, store, line, clock, lang=LangSettings("en", False))
    assert "Your cart is empty" in texts(flow.handle(CUST, "text", "購物車"))
    assert "Open 10:00 AM" in texts(flow.handle(CUST, "text", "菜單"))


def test_default_lang_en_with_auto_detect(menu, store, line, clock):
    flow = mk(menu, store, line, clock, lang=LangSettings("en", True))
    assert "Your cart is empty" in texts(flow.handle(CUST, "postback", "a=cart"))  # 還沒說過話 → 店家預設
    assert "購物車是空的" in texts(flow.handle(CUST, "text", "購物車"))


def test_lang_settings_from_env(monkeypatch):
    monkeypatch.setenv("DEFAULT_LANG", "klingon")
    monkeypatch.setenv("LANG_AUTO_DETECT", "0")
    s = LangSettings.from_env()
    assert s.default == "zh_TW" and s.auto_detect is False
    monkeypatch.setenv("DEFAULT_LANG", "en")
    monkeypatch.delenv("LANG_AUTO_DETECT")
    assert LangSettings.from_env() == LangSettings("en", True)


# ---------------------------------------------------------------- 看不懂
def test_unknown_gives_bilingual_hint_and_buttons(flow):
    r = flow.handle(CUST, "text", "blah blah what")
    assert len(r) == 1 and r[0]["type"] == "text"
    assert ZH_HINT in r[0]["text"] and EN_HINT in r[0]["text"]
    items = r[0]["quickReply"]["items"]
    assert 3 <= len(items) <= 13
    for it in items:
        a = it["action"]
        assert a["type"] == "postback" and len(a["label"]) <= 20 and a["data"]
    data = [it["action"]["data"] for it in items]
    assert {"a=menu", "a=cart", "a=orders", "a=lang&v=en", "a=lang&v=zh_TW"} <= set(data)
    labels = [it["action"]["label"] for it in items]
    assert "看菜單 Menu" in labels and "English" in labels and "中文" in labels
    assert all(flow.handle(CUST, "postback", d) for d in data)  # 每個按鈕都能用


def test_help_has_language_buttons(flow):
    r = flow.handle(CUST, "text", "help")
    assert "Here's what I can do" in r[0]["text"]
    assert any(i["action"]["data"] == "a=lang&v=zh_TW" for i in r[0]["quickReply"]["items"])


# ---------------------------------------------------------------- 英文流程、格式
def test_english_order_flow_formats(menu, store, line, clock):
    flow = mk(menu, store, line, clock)
    flow.handle(STAFF, "text", "hi")  # 店員用英文 → 推播給店員也是英文
    flow.handle(CUST, "text", "menu")
    cat = json.dumps(flow.handle(CUST, "postback", "a=cat&c=1"), ensure_ascii=False)
    assert "Pearl Milk Tea" in cat and "from NT$55" in cat and "Add to cart" in cat
    asks = flow.handle(CUST, "postback", "a=pick&i=m01")
    assert "choose your size" in texts(asks) and "Large +NT$10" in texts(asks)
    for d in ("a=set&k=size&v=L", "a=set&k=sugar&v=half", "a=set&k=ice&v=less", "a=tp&v=pearl"):
        r = flow.handle(CUST, "postback", d)
    assert "any toppings" in texts(r) and "✓Pearls +NT$10" in texts(r)
    flow.handle(CUST, "postback", "a=tpdone")
    cart = texts(flow.handle(CUST, "postback", "a=qty&v=2"))
    assert "Pearl Milk Tea ×2" in cart and "NT$150" in cart and "Large/Half sugar/Less ice/+Pearls" in cart
    assert "What time" in texts(flow.handle(CUST, "text", "checkout"))
    assert "couldn't read" in texts(flow.handle(CUST, "text", "soonish"))
    assert "at least 15 minutes" in texts(flow.handle(CUST, "text", "2:05 PM"))
    note = texts(flow.handle(CUST, "text", "3pm"))
    assert "Pickup at 3:00 PM" in note
    conf = texts(flow.handle(CUST, "text", "no sugar issues"))
    assert "Pickup: 3:00 PM" in conf and "Total NT$150 (pay at the counter)" in conf
    out = flow.handle(CUST, "text", "Confirm")
    assert "Order placed! Your number is 261207-001" in texts(out)
    assert "Pending" in texts(out) and "Notes: no sugar issues" in texts(out)
    assert "New order 261207-001" in texts(line.pushes[0][1])
    assert store.get_order("261207-001")["total"] == 150
    # 訂單本身仍以中文快照存（CSV 匯出用），英文名另存
    assert store.get_order("261207-001")["items"][0]["name"] == "珍珠奶茶"
    assert "Pearl Milk Tea" in texts(flow.handle(CUST, "text", "my orders"))


@pytest.mark.parametrize("t,want", [
    ("15:30", (15, 30)), ("1530", (15, 30)), ("9:05", (9, 5)), ("3:30pm", (15, 30)), ("3:30 PM", (15, 30)), ("3pm", (15, 0)),
    ("12am", (0, 0)), ("12pm", (12, 0)), ("12:30 AM", (0, 30)), ("１５：３０", (15, 30)),
    ("15", None), ("24:00", None), ("13pm", None), ("0am", None), ("9:60", None), ("soon", None), ("", None),
])
def test_parse_pickup_time(t, want):
    assert parse_pickup_time(t) == want


def test_text_confirm_and_cancel_intents(flow):
    assert "no order waiting" in texts(flow.handle(CUST, "text", "confirm"))
    add_item(flow, CUST, "t01", "a=set&k=size&v=M", "a=set&k=sugar&v=half", "a=set&k=ice&v=less")
    flow.handle(CUST, "text", "checkout")
    assert "Checkout cancelled" in texts(flow.handle(CUST, "text", "cancel")) and len(sess(flow)["cart"]) == 1
    flow.handle(CUST, "text", "checkout")
    flow.handle(CUST, "text", "asap")
    flow.handle(CUST, "text", "no notes")
    assert "Order placed" in texts(flow.handle(CUST, "text", "confirm"))
    mine = texts(flow.handle(CUST, "text", "cancel"))  # 沒在結帳 → 列出訂單，可按取消鈕
    assert "Cancel order" in mine and "261207-001" in mine
    assert "cancelled" in texts(flow.handle(CUST, "postback", "a=ccancel&o=261207-001"))


def test_zh_wording_unchanged_for_core_messages(flow):
    assert "營業時間 10:00–21:00" in texts(flow.handle(CUST, "text", "菜單"))
    assert "$55 起" in texts(flow.handle(CUST, "postback", "a=cat&c=1"))
    add_item(flow, CUST, "s01")
    assert "請輸入取餐時間（24 小時制，例如 15:30）" in texts(flow.handle(CUST, "postback", "a=checkout"))


def test_render_error_localised(menu):
    with pytest.raises(MenuError) as e:
        menu.price_line({"item_id": "s02", "qty": 1})
    assert "售完" in str(e.value)
    assert render_error(e.value, Tr("en")) == "Sorry, Chicken Nuggets (1 serving) is sold out"
    with pytest.raises(MenuError) as e:
        menu.price_line({"item_id": "t01", "qty": 1})
    assert "尺寸" in str(e.value) and "size" in render_error(e.value, Tr("en"))


def test_menu_hours_text_formats(menu):
    assert menu.hours_text(Tr("zh_TW")) == "10:00–21:00" and menu.hours_text(Tr("en")) == "10:00 AM–9:00 PM"
