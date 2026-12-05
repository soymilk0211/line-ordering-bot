import pytest

from linebot_ordering.menu import MAX_QTY, Menu, MenuError


def line(**kw):
    return {"item_id": "m01", "size": "M", "sugar": "full", "ice": "normal", "toppings": [], "qty": 1, **kw}


def test_base_and_size(menu):
    assert menu.price_line(line())["unit"] == 55
    assert menu.price_line(line(size="L"))["unit"] == 65  # 大杯 +10


def test_toppings_added_per_cup(menu):
    p = menu.price_line(line(size="L", toppings=["pearl", "pudding"], qty=3))
    assert p["unit"] == 55 + 10 + 10 + 15
    assert p["total"] == p["unit"] * 3
    assert isinstance(p["total"], int)


def test_cart_total_sums_lines(menu):
    _, total = menu.price_cart([line(), {"item_id": "s01", "qty": 2}])
    assert total == 55 + 100


@pytest.mark.parametrize("bad", [
    {"item_id": "nope"}, {"qty": 0}, {"qty": MAX_QTY + 1}, {"qty": "2"}, {"qty": True}, {"qty": 1.5},
    {"size": "XL"}, {"size": None}, {"toppings": ["pearl", "pearl"]}, {"toppings": ["ghost"]},
])
def test_invalid_lines_rejected(menu, bad):
    with pytest.raises(MenuError):
        menu.price_line(line(**bad))


def test_option_not_offered_rejected(menu):
    with pytest.raises(MenuError):
        menu.price_line({"item_id": "s01", "size": "L", "qty": 1})  # 地瓜球沒有尺寸
    with pytest.raises(MenuError):
        menu.price_line(line(item_id="t01", toppings=["pearl"]))  # 青茶不能加料


def test_sold_out_and_empty_cart(menu):
    with pytest.raises(MenuError, match="售完"):
        menu.price_line({"item_id": "s02", "qty": 1})
    with pytest.raises(MenuError):
        menu.price_cart([])


def test_client_supplied_price_is_ignored(menu):
    p = menu.price_line(line(price=1, unit=1, total=1, delta=-50))
    assert p["unit"] == 55


def test_menu_validation(tmp_path):
    import json
    raw = json.load(open("menu.json", encoding="utf-8"))
    raw["items"][0]["price"] = 35.5
    f = tmp_path / "m.json"
    f.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(MenuError):
        Menu.load(f)


def test_business_hours(menu):
    from tests.conftest import Clock
    assert menu.accepting_orders(Clock(14, 0)())
    assert not menu.accepting_orders(Clock(9, 59)())
    assert menu.accepting_orders(Clock(20, 45)())  # 最後點餐 = 20:45
    assert not menu.accepting_orders(Clock(20, 46)())
    assert not menu.accepting_orders(Clock(22, 0)())


def test_pickup_rules(menu):
    from datetime import timedelta
    now = __import__("tests.conftest", fromlist=["Clock"]).Clock(14, 0)()
    assert menu.pickup_valid(now, now + timedelta(minutes=20)) is None
    assert menu.pickup_valid(now, now + timedelta(minutes=5))  # 太快
    assert menu.pickup_valid(now, now + timedelta(days=1))  # 非今日
    assert menu.pickup_valid(now, now.replace(hour=21, minute=30))  # 打烊後
