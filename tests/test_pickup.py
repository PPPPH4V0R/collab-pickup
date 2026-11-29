# Tests for the pickup flow: staff move a paid order through PREPARING,
# READY and PICKED_UP. In-memory repository, paid through the fake provider
# of test_worker.py.
# Run from the project root: python -m pytest -q tests/test_pickup.py
from datetime import datetime, timedelta, timezone
import pytest
from app import domain
from test_worker import Shop


@pytest.fixture
def shop():
    return Shop()


def paid_order(shop):
    order_id = shop.order()
    shop.worker.run_once()
    assert shop.status(order_id) == "PAID"
    return order_id


def test_staff_take_a_paid_order_through_every_step(shop):
    order_id = paid_order(shop)
    steps = [shop.service.advance_order(order_id)["status"] for _ in range(3)]
    assert steps == ["PREPARING", "READY", "PICKED_UP"]
    assert shop.status(order_id) == "PICKED_UP"


def test_picked_up_order_has_no_next_step(shop):
    order_id = paid_order(shop)
    for _ in range(3):
        shop.service.advance_order(order_id)
    with pytest.raises(domain.OrderNotAdvanceable):
        shop.service.advance_order(order_id)


def test_unpaid_order_cannot_be_prepared(shop):
    shop.provider.mode = "down"
    order_id = shop.order()
    with pytest.raises(domain.OrderNotAdvanceable):
        shop.service.advance_order(order_id)


def test_order_being_prepared_cannot_be_cancelled(shop):
    order_id = paid_order(shop)
    shop.service.advance_order(order_id)
    with pytest.raises(domain.OrderNotCancellable):
        shop.service.cancel_order("u-alice", order_id)
    assert shop.stock() == (9, 2)                  # nothing given back


def test_queue_lists_paid_orders_with_the_gift_to_hand_over(shop):
    shop.provider.mode = "down"
    unpaid = shop.order("k0")
    shop.worker.run_once()                         # its charge fails and waits to retry
    shop.provider.mode = "ok"
    paid = paid_order(shop)
    queue = shop.service.orders_in_progress()["orders"]
    assert [(o["orderId"], o["customer"], o["status"]) for o in queue] == [(paid, "alice", "PAID")]
    assert [b["included"] for b in queue[0]["bonus"]] == [True]
    assert unpaid not in [o["orderId"] for o in queue]


def test_picked_up_orders_leave_the_queue(shop):
    order_id = paid_order(shop)
    for _ in range(3):
        shop.service.advance_order(order_id)
    assert order_id not in [o["orderId"] for o in shop.service.orders_in_progress()["orders"]]


def test_unknown_order_cannot_be_advanced(shop):
    with pytest.raises(domain.OrderNotFound):
        shop.service.advance_order("ord_missing")


# ---------- estimated pickup time ----------

def test_order_is_ready_fifteen_minutes_after_it_was_placed(shop):
    placed = shop.service.get_order("u-alice", shop.order())
    created = datetime.fromisoformat(placed["createdAt"])
    assert datetime.fromisoformat(placed["readyBy"]) - created == domain.PREP_TIME


def test_menu_tells_when_an_order_placed_now_would_be_ready(shop):
    before = datetime.now(timezone.utc).replace(microsecond=0)
    ready = datetime.fromisoformat(shop.service.get_menu()["readyIfOrderedNow"])
    assert timedelta(minutes=14) < ready - before <= domain.PREP_TIME + timedelta(seconds=1)
