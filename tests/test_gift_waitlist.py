# Tests for the gift waitlist: a combo unit ordered after the combo's bonus
# gifts ran out can wait for one. Returned gifts go to the first unit in
# line; restocked gifts too, unless the combo clears its line on restock.
# Domain rules on plain objects, then the use cases on the in-memory
# repository (with the payment worker and its fake provider).
# Run from the project root: python -m pytest -q tests/test_gift_waitlist.py
from datetime import datetime, timedelta, timezone
import pytest
from app import domain
from app.domain import Bonus, BonusStock, Item
from test_worker import Shop

SET = [{"itemId": "combo-hero-set", "qty": 1}]
WAIT = [{"itemId": "combo-hero-set", "qty": 1, "waitForGift": True}]


# ---------- domain ----------

def waiting(id, combo="set"):
    return Bonus(combo, False, waiting=True, id=id)


def test_returned_or_restocked_gifts_go_to_the_line_first_oldest_first():
    stock = BonusStock("set", 0)
    first, second = waiting(1), waiting(2)
    assert domain.hand_out_gifts(1, [first, second], stock) == [first]
    assert (first.included, first.waiting, second.waiting, stock.remaining) == (True, False, True, 0)


def test_gifts_left_after_the_line_go_to_stock():
    stock = BonusStock("set", 0)
    assert len(domain.hand_out_gifts(3, [waiting(1)], stock)) == 1
    assert stock.remaining == 2


def test_a_combo_that_clears_its_line_puts_every_restocked_gift_in_stock():
    stock = BonusStock("set", 0, clear_waitlist_on_restock=True)
    line = [waiting(1), waiting(2)]
    given, cleared = domain.restock_gifts(stock, 3, line)
    assert (given, cleared, stock.remaining) == ([], line, 3)
    assert not any(b.waiting or b.included for b in line)


def test_a_combo_that_keeps_its_line_serves_it_first_on_restock():
    stock = BonusStock("set", 0)
    given, cleared = domain.restock_gifts(stock, 3, [waiting(1), waiting(2)])
    assert (len(given), cleared, stock.remaining) == (2, [], 1)


def test_only_a_combo_line_can_wait_for_a_gift():
    items = {"fries": Item("fries", "Fries", "single", "4.50", False, None)}
    with pytest.raises(domain.WaitlistNotAllowed):
        domain.units_needed([("fries", 1, None, True)], items)


def test_leaving_twice_or_after_a_gift_changes_nothing():
    bonus = waiting(1)
    bonus.take_gift()
    bonus.leave()
    assert (bonus.included, bonus.waiting) == (True, False)


# ---------- use cases (in memory) ----------

class GiftShop(Shop):
    """The demo shop with its 3 Hero Set gifts already given to alice's
    first three orders, and three more customers."""
    def __init__(self):
        super().__init__()
        for name in ("bob", "carol", "dave"):
            self.repo.data["users"][name] = {"id": f"u-{name}", "username": name,
                                             "password_hash": "", "role": "customer"}
        self.alice = [self.order(f"a{n}") for n in range(3)]

    def wait(self, user, key="w"):
        return self.service.place_order(f"u-{user}", key, WAIT).value

    def bonus(self, user, order_id):
        return self.service.get_order(f"u-{user}", order_id)["bonus"][0]

    def gifts(self):
        return self.stock()[1]


@pytest.fixture
def shop():
    return GiftShop()


def test_ordering_after_the_gifts_ran_out_can_join_the_line(shop):
    assert shop.gifts() == 0
    bob, carol = shop.wait("bob"), shop.wait("carol")
    assert [(b["waiting"], b["ahead"]) for b in (bob["bonus"][0], carol["bonus"][0])] == \
        [(True, 0), (True, 1)]
    menu = {i["id"]: i for i in shop.service.get_menu()["items"]}
    assert menu["combo-hero-set"]["giftWaitlistLength"] == 2


def test_without_asking_to_wait_the_gift_has_simply_run_out(shop):
    out = shop.service.place_order("u-bob", "k", SET).value
    assert (out["bonus"][0]["included"], out["bonus"][0]["waiting"]) == (False, False)


def test_asking_to_wait_while_gifts_are_left_just_gets_one(shop):
    shop.service.cancel_order("u-alice", shop.alice[0])      # one gift back in stock
    out = shop.wait("bob")
    assert (out["bonus"][0]["included"], out["bonus"][0]["waiting"]) == (True, False)


def test_a_returned_gift_goes_to_the_first_in_line_not_to_stock(shop):
    bob, carol = shop.wait("bob"), shop.wait("carol")
    shop.service.cancel_order("u-alice", shop.alice[0])
    assert shop.bonus("bob", bob["orderId"])["included"]
    assert shop.bonus("carol", carol["orderId"])["ahead"] == 0     # moved up
    assert shop.gifts() == 0


def test_with_nobody_waiting_a_returned_gift_goes_to_stock(shop):
    shop.service.cancel_order("u-alice", shop.alice[0])
    assert shop.gifts() == 1


def test_a_waiting_order_that_ends_leaves_the_line(shop):
    bob, carol = shop.wait("bob"), shop.wait("carol")
    shop.service.cancel_order("u-bob", bob["orderId"])
    assert shop.service.my_gift_waitlist("u-bob")["entries"] == []
    assert shop.bonus("carol", carol["orderId"])["ahead"] == 0


def test_a_gift_given_to_an_order_that_then_ends_goes_to_the_next_in_line(shop):
    bob, carol = shop.wait("bob"), shop.wait("carol")
    shop.service.cancel_order("u-alice", shop.alice[0])         # bob gets it
    shop.service.cancel_order("u-bob", bob["orderId"])          # and gives it back
    assert shop.bonus("carol", carol["orderId"])["included"]
    assert shop.gifts() == 0


def test_a_picked_up_order_leaves_the_line(shop):
    bob = shop.wait("bob")
    shop.run_until_quiet()                                       # everything paid
    for _ in range(3):
        shop.service.advance_order(bob["orderId"])
    assert shop.service.my_gift_waitlist("u-bob")["entries"] == []
    shop.service.cancel_order("u-alice", shop.alice[0])
    assert shop.gifts() == 1                             # nobody is waiting any more


def test_leaving_the_line_moves_the_others_up(shop):
    shop.wait("bob")
    carol = shop.wait("carol")
    entry = shop.service.my_gift_waitlist("u-bob")["entries"][0]
    left = shop.service.leave_gift_waitlist("u-bob", int(entry["entryId"]))
    assert (left["waiting"], left["included"]) == (False, False)
    assert shop.bonus("carol", carol["orderId"])["ahead"] == 0


def test_cannot_leave_someone_elses_place_in_line(shop):
    shop.wait("bob")
    entry = shop.service.my_gift_waitlist("u-bob")["entries"][0]
    with pytest.raises(domain.WaitlistEntryNotFound):
        shop.service.leave_gift_waitlist("u-carol", int(entry["entryId"]))


def test_a_restock_serves_the_line_first(shop):
    bob, carol = shop.wait("bob"), shop.wait("carol")
    out = shop.service.add_bonus_gifts("combo-hero-set", 3)
    assert (out["toWaitlist"], out["toStock"], out["waitlistCleared"]) == (2, 1, False)
    assert shop.bonus("bob", bob["orderId"])["included"]
    assert shop.bonus("carol", carol["orderId"])["included"]
    assert shop.gifts() == 1


def test_a_combo_that_clears_its_line_on_restock(shop):
    shop.service.add_menu_item("duo", "Duo", "combo", "9.00", None, None,
                               [{"itemId": "drink-blue-soda", "qty": 1}], 0,
                               clear_waitlist_on_restock=True)
    bob = shop.service.place_order("u-bob", "d", [{"itemId": "duo", "qty": 1,
                                                    "waitForGift": True}]).value
    out = shop.service.add_bonus_gifts("duo", 2)
    assert (out["toWaitlist"], out["toStock"], out["waitlistCleared"]) == (0, 2, True)
    assert shop.service.get_order("u-bob", bob["orderId"])["bonus"][0]["waiting"] is False
    menu = {i["id"]: i for i in shop.service.get_menu()["items"]}
    assert (menu["duo"]["bonusRemaining"], menu["duo"]["giftWaitlistLength"]) == (2, 0)


def test_a_scheduled_release_follows_the_same_rule_as_a_restock(shop):
    bob = shop.wait("bob")
    shop.run_until_quiet()                               # paid, so nothing expires below
    shop.service.add_bonus_gifts("combo-hero-set", 2, datetime.now(timezone.utc) + timedelta(hours=1))
    assert not shop.bonus("bob", bob["orderId"])["included"]
    shop.clock.advance(hours=2)
    shop.worker.run_once()
    assert shop.bonus("bob", bob["orderId"])["included"]
    assert shop.gifts() == 1


def test_gifts_are_never_lost_or_made_up(shop):
    shop.wait("bob")
    carol = shop.wait("carol")
    shop.wait("dave")
    shop.service.cancel_order("u-alice", shop.alice[0])
    shop.service.cancel_order("u-carol", carol["orderId"])
    shop.service.add_bonus_gifts("combo-hero-set", 2)
    shop.service.cancel_order("u-alice", shop.alice[1])
    with shop.repo.unit_of_work() as uow:
        orders = uow.repo.data["orders"].values()
        held = sum(b.included for o in orders if o.status not in domain.ENDED_UNPAID
                   for b in o.bonuses)
    assert shop.gifts() + held == 3 + 2                  # stock + gifts in live orders = total
