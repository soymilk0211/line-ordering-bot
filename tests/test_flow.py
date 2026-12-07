import pytest

from linebot_ordering.store import export_orders_csv
from tests.conftest import CUST, STAFF, Clock, add_item, place_order, texts

BUBBLE_TEA = ("a=set&k=size&v=L", "a=set&k=sugar&v=half", "a=set&k=ice&v=less")


def cart(flow, uid=CUST):
    return flow.store.get_session(uid).get("cart", [])


def test_menu_is_flex_carousel(flow):
    msgs = flow.handle(CUST, "text", "菜單")
    fl = [m for m in msgs if m["type"] == "flex"][0]
    assert fl["contents"]["type"] == "carousel"
    items = flow.handle(CUST, "postback", "a=cat&c=0")[0]
    assert items["contents"]["type"] == "carousel" and len(items["contents"]["contents"]) <= 12
    assert flow.handle(CUST, "postback", "a=cat&c=99")[0]["type"] == "text"


def test_add_with_options_and_toppings(flow):
    flow.handle(CUST, "postback", "a=pick&i=m01")
    for d in ("a=set&k=size&v=L", "a=set&k=sugar&v=half", "a=set&k=ice&v=less", "a=tp&v=pearl", "a=tp&v=pudding", "a=tp&v=pearl", "a=tpdone"):
        flow.handle(CUST, "postback", d)
    msgs = flow.handle(CUST, "postback", "a=qty&v=2")
    assert cart(flow) == [{"item_id": "m01", "size": "L", "sugar": "half", "ice": "less", "toppings": ["pudding"], "qty": 2}]
    assert "$160" in texts(msgs)  # (55+10+15)*2，珍珠點兩次 = 取消


def test_item_without_options_goes_to_qty(flow):
    msgs = flow.handle(CUST, "postback", "a=pick&i=s01")
    assert "要幾份" in texts(msgs)


def test_same_spec_merges_and_other_spec_separate(flow):
    add_item(flow, CUST, "t01", *BUBBLE_TEA)
    add_item(flow, CUST, "t01", *BUBBLE_TEA, qty=2)
    add_item(flow, CUST, "t01", "a=set&k=size&v=M", "a=set&k=sugar&v=none", "a=set&k=ice&v=none")
    assert [l["qty"] for l in cart(flow)] == [3, 1]


def test_cart_inc_dec_del_clear(flow):
    add_item(flow, CUST, "t01", *BUBBLE_TEA)
    flow.handle(CUST, "postback", "a=inc&n=0")
    assert cart(flow)[0]["qty"] == 2
    flow.handle(CUST, "postback", "a=dec&n=0")
    flow.handle(CUST, "postback", "a=dec&n=0")  # 減到 0 → 移除
    assert cart(flow) == []
    add_item(flow, CUST, "s01")
    flow.handle(CUST, "postback", "a=del&n=0")
    assert cart(flow) == []
    add_item(flow, CUST, "s01")
    flow.handle(CUST, "text", "清空購物車")
    assert cart(flow) == []
    assert "空的" in texts(flow.handle(CUST, "text", "購物車"))
    flow.handle(CUST, "postback", "a=inc&n=7")  # 越界索引不崩潰


def test_invalid_postbacks_are_safe(flow):
    for d in ("a=set&k=size&v=L", "a=qty&v=2", "a=pick&i=nope", "a=pick&i=s02", "a=zzz", "garbage", "a=confirm&t=abc",
              "a=st&o=x&s=done", "a=inc&n=abc", "a=ccancel&o=nothing"):
        msgs = flow.handle(CUST, "postback", d)
        assert msgs and msgs[0]["type"] in ("text", "flex")
    flow.handle(CUST, "postback", "a=pick&i=t01")
    assert "無效" in texts(flow.handle(CUST, "postback", "a=set&k=size&v=XXL"))
    assert "無效" in texts(flow.handle(CUST, "postback", "a=set&k=toppings&v=pearl"))
    assert "不正確" in texts(flow.handle(CUST, "postback", "a=qty&v=999"))
    assert cart(flow) == []


def test_full_order_flow_and_staff_notified(flow, line):
    msgs, _ = place_order(flow)
    assert "訂單已送出" in texts(msgs) and "261207-001" in texts(msgs)
    assert cart(flow) == []
    o = flow.store.get_order("261207-001")
    assert o["status"] == "pending" and o["total"] == 35 and o["user_id"] == CUST
    assert o["pickup_at"][11:16] == "14:16"  # 14:00 + 備餐 15 分，進位到下一分鐘
    to, pushed = line.pushes[0]
    assert to == STAFF and "261207-001" in texts(pushed)
    # 店員通知內含狀態按鈕
    assert "a=st&o=261207-001&s=preparing" in texts(pushed)


def test_order_numbers_sequential_per_day(flow, clock):
    place_order(flow, "U1"); place_order(flow, "U2")
    from datetime import timedelta
    clock.t += timedelta(days=1) - timedelta(hours=1)  # 隔天仍在營業時間
    place_order(flow, "U3")
    nos = [o["order_no"] for o in flow.store.list_orders(limit=10)]
    assert sorted(nos) == ["261207-001", "261207-002", "261208-001"]


def test_staff_status_flow_and_customer_push(flow, line):
    place_order(flow)
    line.pushes.clear()
    for cmd, label in (("製作中 261207-001", "製作中"), ("可取餐 #1", "可取餐"), ("完成 001", "已完成")):
        out = flow.handle(STAFF, "text", cmd)
        assert "已更新" in texts(out) and label in texts(out)
    assert [p[0] for p in line.pushes] == [CUST] * 3  # 每次狀態改變客人都收到推播
    assert "開始製作" in texts(line.pushes[0][1]) and "取餐" in texts(line.pushes[1][1])
    assert flow.store.get_order("261207-001")["status"] == "done"


def test_staff_via_postback_button_and_cancel(flow, line):
    place_order(flow)
    line.pushes.clear()
    flow.handle(STAFF, "postback", "a=st&o=261207-001&s=cancelled")
    assert flow.store.get_order("261207-001")["status"] == "cancelled"
    assert "取消" in texts(line.pushes[0][1])


def test_non_staff_cannot_change_status(flow, line):
    place_order(flow)
    line.pushes.clear()
    for kind, d in (("text", "完成 261207-001"), ("text", "製作中 1"), ("text", "取消 261207-001"),
                    ("postback", "a=st&o=261207-001&s=done"), ("text", "待處理")):
        assert "僅限店員" in texts(flow.handle(CUST, kind, d))
    assert flow.store.get_order("261207-001")["status"] == "pending"
    assert line.pushes == []


def test_invalid_transitions_and_idempotent_button(flow, line):
    place_order(flow)
    assert "不能改成" in texts(flow.handle(STAFF, "text", "完成 1"))  # pending 不能直接完成
    flow.handle(STAFF, "text", "製作中 1")
    line.pushes.clear()
    assert "已經是" in texts(flow.handle(STAFF, "text", "製作中 1"))  # 重複按
    assert line.pushes == []  # 不重複通知客人
    flow.handle(STAFF, "text", "取消 1")
    assert "不能改成" in texts(flow.handle(STAFF, "text", "製作中 1"))  # 終態
    assert "找不到" in texts(flow.handle(STAFF, "text", "完成 999"))


def test_push_failure_does_not_roll_back_status(flow, line):
    place_order(flow)
    line.push_ok = False
    out = flow.handle(STAFF, "text", "製作中 1")
    assert "通知客人失敗" in texts(out)
    assert flow.store.get_order("261207-001")["status"] == "preparing"


def test_staff_list(flow):
    place_order(flow)
    assert "261207-001" in texts(flow.handle(STAFF, "text", "待處理"))


def test_customer_cancel_only_when_pending_and_own(flow, line):
    place_order(flow)
    assert "找不到" in texts(flow.handle("U_other", "postback", "a=ccancel&o=261207-001"))
    flow.handle(STAFF, "text", "製作中 1")
    assert "無法由客人取消" in texts(flow.handle(CUST, "postback", "a=ccancel&o=261207-001"))
    place_order(flow)
    line.pushes.clear()
    assert "已取消" in texts(flow.handle(CUST, "postback", "a=ccancel&o=261207-002"))
    assert flow.store.get_order("261207-002")["status"] == "cancelled" and line.pushes[0][0] == STAFF


def test_closed_hours_blocks_checkout_and_confirm(flow, clock):
    clock.t = Clock(22, 0).t
    add_item(flow, CUST, "t01", *BUBBLE_TEA)  # 瀏覽、加購物車仍可
    assert "不在接單時間" in texts(flow.handle(CUST, "postback", "a=checkout"))
    assert flow.store.list_orders() == []


def test_hours_close_between_steps(flow, clock):
    add_item(flow, CUST, "t01", *BUBBLE_TEA)
    flow.handle(CUST, "postback", "a=checkout")
    flow.handle(CUST, "postback", "a=pk&v=asap")
    flow.handle(CUST, "postback", "a=nonote")
    clock.t = Clock(20, 50).t  # 過了最後點餐時間
    assert "不在接單時間" in texts(flow.handle(CUST, "postback", "a=confirm&t=45"))
    assert flow.store.list_orders() == []


def test_before_opening_rejected(flow, clock):
    clock.t = Clock(9, 0).t
    add_item(flow, CUST, "s01")
    assert "不在接單時間" in texts(flow.handle(CUST, "postback", "a=checkout"))


def test_pickup_time_validation(flow):
    add_item(flow, CUST, "s01")
    flow.handle(CUST, "postback", "a=checkout")
    for bad in ("abc", "25:00", "14:05", "13:00", "21:30", "9:00"):
        out = texts(flow.handle(CUST, "text", bad))
        assert "請" in out and "備註" not in out
    assert "備註" in texts(flow.handle(CUST, "text", "15:30"))
    assert flow.store.get_session(CUST)["pickup"].endswith("15:30:00+08:00")


def test_note_sanitized_and_truncated(flow):
    add_item(flow, CUST, "s01")
    flow.handle(CUST, "postback", "a=checkout"); flow.handle(CUST, "text", "1530")
    flow.handle(CUST, "text", "少糖\x00\x07" + "x" * 300)
    note = flow.store.get_session(CUST)["note"]
    assert len(note) == 100 and "\x00" not in note and note.startswith("少糖")


def test_confirm_is_idempotent(flow, line):
    msgs, _ = place_order(flow)
    total = 35
    again = flow.handle(CUST, "postback", f"a=confirm&t={total}")  # LINE 重送 / 連按
    assert "沒有待確認" in texts(again)
    assert len(flow.store.list_orders()) == 1 and len(line.pushes) == 1


def test_client_total_mismatch_requires_reconfirm(flow):
    add_item(flow, CUST, "t01", *BUBBLE_TEA)
    flow.handle(CUST, "postback", "a=checkout"); flow.handle(CUST, "postback", "a=pk&v=asap"); flow.handle(CUST, "postback", "a=nonote")
    out = flow.handle(CUST, "postback", "a=confirm&t=1")  # 竄改金額
    assert "金額有變動" in texts(out) and flow.store.list_orders() == []


def test_order_stores_server_computed_snapshot(flow):
    place_order(flow)
    o = flow.store.get_order("261207-001")
    assert o["items"][0]["unit"] == 35 and o["total"] == 35


def test_orders_csv_export_columns(flow):
    place_order(flow)
    csv_text = export_orders_csv(flow.store.list_orders())
    head = csv_text.splitlines()[0]
    assert head == "order_id,customer_name,phone_last4,items,total,paid,status,shipped_at,carrier,tracking_no,updated_at"
    assert "261207-001" in csv_text and "待處理" in csv_text


def test_my_orders(flow):
    assert "沒有訂單" in texts(flow.handle(CUST, "text", "我的訂單"))
    place_order(flow)
    assert "261207-001" in texts(flow.handle(CUST, "text", "我的訂單"))
    assert "沒有訂單" in texts(flow.handle("U_other", "text", "我的訂單"))  # 看不到別人的


@pytest.mark.parametrize("data", ["a=menu&" + "&".join(f"k{i}=1" for i in range(40)), "a=cat&c=" + "9" * 400])
def test_malformed_postback_gets_polite_reply(flow, data):
    msgs = flow.handle("U_cust", "postback", data)
    assert msgs and msgs[0]["type"] == "text"
