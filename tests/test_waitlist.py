# Tests for the waitlist: a unit that comes back goes straight to the first
# person waiting, is held for them for a short time, and passes on if they
# do not take it. Domain rules on plain objects, then the use cases on the
# in-memory repository (with the payment worker and its fake provider).
# Run from the project root: python -m pytest -q tests/test_waitlist.py
from datetime import datetime, timedelta, timezone
import pytest
from app import domain
from app.domain import Batch, Claim, Item, Order, WaitlistEntry
from test_worker import Shop

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
BURGER = Item("burger-hero", "Hero Burger", "single", "14.00", True, 2)


def waiting(entry_id, user_id, minutes_ago):
    return WaitlistEntry(entry_id, "burger-hero", user_id, domain.WAITING,
                         NOW - timedelta(minutes=minutes_ago))


def cancelled_order(qty):
    """An order of qty burgers from batch b1, as give_back() leaves it."""
    return Order("ord_1", "u-alice", domain.CANCELLED, 0, "CAD", NOW, NOW, [],
                 [Claim("b1", "burger-hero", qty)], [])


# ---------- domain ----------

def test_join_only_a_sold_out_limited_single_item():
    assert domain.join_waitlist(BURGER, 0, "u-bob", NOW).status == domain.WAITING
    with pytest.raises(domain.ItemNotSoldOut):
        domain.join_waitlist(BURGER, 3, "u-bob", NOW)
    fries = Item("fries", "Fries", "single", "4.50", False, None)
    combo = Item("set", "Hero Set", "combo", "19.00", False, None, {"burger-hero": 1})
    for item in (fries, combo):
        with pytest.raises(domain.WaitlistNotAllowed):
            domain.join_waitlist(item, 0, "u-bob", NOW)


def test_returned_unit_goes_to_the_first_in_line_not_back_on_sale():
    batch = Batch("b1", "burger-hero", NOW, 10, 1)          # give_back() put 1 back
    bob, carol = waiting(1, "u-bob", 10), waiting(2, "u-carol", 5)
    offered = domain.offer_returned_units(cancelled_order(1), {"b1": batch},
                                          [bob, carol], NOW)
    assert offered == [bob] and batch.remaining == 0
    assert (bob.status, bob.batch_id) == (domain.OFFERED, "b1")
    assert bob.offer_expires_at == NOW + domain.OFFER_WINDOW
    assert carol.status == domain.WAITING


def test_more_units_than_people_waiting_go_back_on_sale():
    batch = Batch("b1", "burger-hero", NOW, 10, 2)          # 2 came back
    bob = waiting(1, "u-bob", 10)
    domain.offer_returned_units(cancelled_order(2), {"b1": batch}, [bob], NOW)
    assert bob.status == domain.OFFERED and batch.remaining == 1


def test_lapsed_hold_passes_to_the_next_person():
    batch = Batch("b1", "burger-hero", NOW, 10, 0)
    bob, carol = waiting(1, "u-bob", 10), waiting(2, "u-carol", 5)
    bob.offer("b1", NOW)
    later = NOW + domain.OFFER_WINDOW
    bob.lapse(later)
    assert domain.pass_on(batch, "burger-hero", [carol], later) is carol
    assert (bob.status, carol.status, batch.remaining) == (domain.LAPSED, domain.OFFERED, 0)


def test_lapsed_hold_with_nobody_waiting_goes_back_on_sale():
    batch = Batch("b1", "burger-hero", NOW, 10, 0)
    assert domain.pass_on(batch, "burger-hero", [], NOW) is None
    assert batch.remaining == 1


def test_a_hold_lapses_only_when_its_time_is_up():
    bob = waiting(1, "u-bob", 10)
    bob.offer("b1", NOW)
    with pytest.raises(domain.InvalidTransition):
        bob.lapse(NOW + timedelta(minutes=9))


def test_claim_only_while_the_unit_is_held():
    bob = waiting(1, "u-bob", 10)
    with pytest.raises(domain.OfferNotAvailable):
        bob.claim(NOW)                                       # nothing held yet
    bob.offer("b1", NOW)
    with pytest.raises(domain.OfferNotAvailable):
        bob.claim(NOW + domain.OFFER_WINDOW)                 # too late
    order = domain.order_for_offer(bob, "ord_9", BURGER, NOW)
    assert bob.status == domain.CLAIMED
    assert [(c.batch_id, c.qty) for c in order.claims] == [("b1", 1)]
    assert order.total == BURGER.price and order.status == domain.PENDING_PAYMENT


def test_leaving_while_holding_a_unit_says_so():
    bob = waiting(1, "u-bob", 10)
    assert bob.leave() is False                              # nothing was held
    carol = waiting(2, "u-carol", 5)
    carol.offer("b1", NOW)
    assert carol.leave() is True and carol.status == domain.LEFT


# ---------- use cases (in memory) ----------

@pytest.fixture
def shop():
    """The demo shop with every burger sold: alice holds 10 one-burger orders."""
    shop = Shop()
    shop.orders = [shop.order_lines(f"k{n}", [{"itemId": "burger-hero", "qty": 1}])
                   for n in range(10)]
    shop.repo.data["users"]["bob"] = {"id": "u-bob", "username": "bob",
                                      "password_hash": "", "role": "customer"}
    return shop


def burgers_on_sale(shop):
    return shop.stock()[0]


def test_cancelled_unit_is_held_for_the_first_in_line(shop):
    entry = shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])
    mine = shop.service.my_waitlist("u-bob")["entries"][0]
    assert mine["status"] == "OFFERED" and mine["heldUntil"] is not None
    assert burgers_on_sale(shop) == 0                        # never on sale for others
    assert entry["entryId"] == mine["entryId"]


def test_others_cannot_order_the_held_unit(shop):
    shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])
    out = shop.service.place_order("u-alice", "again", [{"itemId": "burger-hero", "qty": 1}])
    assert out.code == "SOLD_OUT"


def test_claimed_unit_becomes_a_paid_order(shop):
    entry = shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])
    order = shop.service.claim_offer("u-bob", int(entry["entryId"]))
    assert order["lines"] == [{"itemId": "burger-hero", "qty": 1, "unitPrice": "14.00",
                              "choices": None}]
    shop.run_until_quiet()                                   # the worker charges it
    assert shop.service.get_order("u-bob", order["orderId"])["status"] == "PAID"
    assert burgers_on_sale(shop) == 0
    assert shop.service.my_waitlist("u-bob")["entries"][0]["status"] == "CLAIMED"


def test_hold_that_lapses_goes_back_on_sale_when_nobody_else_waits(shop):
    shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])
    shop.clock.advance(minutes=11)
    shop.worker.run_once()                                   # the sweep
    assert shop.service.my_waitlist("u-bob")["entries"][0]["status"] == "LAPSED"
    assert burgers_on_sale(shop) == 1


def test_hold_that_lapses_passes_to_the_next_person(shop):
    shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.join_waitlist("u-alice", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])     # bob is first
    shop.clock.advance(minutes=11)
    shop.worker.run_once()
    assert shop.service.my_waitlist("u-alice")["entries"][0]["status"] == "OFFERED"
    assert burgers_on_sale(shop) == 0


def test_leaving_with_a_held_unit_puts_it_back_on_sale(shop):
    entry = shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])
    assert shop.service.leave_waitlist("u-bob", int(entry["entryId"]))["status"] == "LEFT"
    assert burgers_on_sale(shop) == 1


def test_cannot_join_twice_or_while_on_sale(shop):
    shop.service.join_waitlist("u-bob", "burger-hero")
    with pytest.raises(domain.AlreadyOnWaitlist):
        shop.service.join_waitlist("u-bob", "burger-hero")
    with pytest.raises(domain.ItemNotSoldOut):
        shop.service.join_waitlist("u-bob", "drink-blue-soda")


def test_cannot_claim_or_leave_someone_elses_entry(shop):
    entry = shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])
    with pytest.raises(domain.WaitlistEntryNotFound):
        shop.service.claim_offer("u-alice", int(entry["entryId"]))
    with pytest.raises(domain.WaitlistEntryNotFound):
        shop.service.leave_waitlist("u-alice", int(entry["entryId"]))


# ---------- joining again ----------

def test_can_join_again_after_leaving(shop):
    entry = shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.leave_waitlist("u-bob", int(entry["entryId"]))
    again = shop.service.join_waitlist("u-bob", "burger-hero")
    assert again["status"] == "WAITING" and again["entryId"] != entry["entryId"]


def test_can_join_again_after_claiming(shop):
    entry = shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])
    shop.service.claim_offer("u-bob", int(entry["entryId"]))
    assert shop.service.join_waitlist("u-bob", "burger-hero")["status"] == "WAITING"


def test_cannot_join_while_holding_a_unit(shop):
    shop.service.join_waitlist("u-bob", "burger-hero")
    shop.service.cancel_order("u-alice", shop.orders[0])        # bob's entry is OFFERED
    with pytest.raises(domain.AlreadyOnWaitlist):
        shop.service.join_waitlist("u-bob", "burger-hero")
