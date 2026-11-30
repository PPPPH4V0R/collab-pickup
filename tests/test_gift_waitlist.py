# Tests for bonus gifts and their waitlists. A gift is its own thing with
# one stock and one line; every combo linking it shares both. A combo unit
# ordered after a gift ran out can wait for it. Returned gifts go to the
# first in that gift's line; restocked gifts too, unless the gift clears its
# line on restock.
# Domain rules on plain objects, then the use cases on the in-memory
# repository (with the payment worker and its fake provider).
# Run from the project root: python -m pytest -q tests/test_gift_waitlist.py
from datetime import datetime, timedelta, timezone
import pytest
from app import domain
from app.domain import Bonus, Gift, Item
from test_worker import Shop

SET = [{"itemId": "combo-hero-set", "qty": 1}]
WAIT = [{"itemId": "combo-hero-set", "qty": 1, "waitForGift": True}]


# ---------- domain ----------

def waiting(id, combo="set"):
    return Bonus(combo, "sticker", False, waiting=True, id=id)


def test_returned_or_restocked_gifts_go_to_the_line_first_oldest_first():
    stock = Gift("sticker", "Sticker", 0)
    first, second = waiting(1), waiting(2)
    assert domain.hand_out_gifts(1, [first, second], stock) == [first]
    assert (first.included, first.waiting, second.waiting, stock.remaining) == (True, False, True, 0)


def test_gifts_left_after_the_line_go_to_stock():
    stock = Gift("sticker", "Sticker", 0)
    assert len(domain.hand_out_gifts(3, [waiting(1)], stock)) == 1
    assert stock.remaining == 2


def test_a_gift_that_clears_its_line_puts_every_restocked_one_in_stock():
    stock = Gift("sticker", "Sticker", 0, clear_waitlist_on_restock=True)
    line = [waiting(1), waiting(2)]
    given, cleared = domain.restock_gifts(stock, 3, line)
    assert (given, cleared, stock.remaining) == ([], line, 3)
    assert not any(b.waiting or b.included for b in line)


def test_a_gift_that_keeps_its_line_serves_it_first_on_restock():
    stock = Gift("sticker", "Sticker", 0)
    given, cleared = domain.restock_gifts(stock, 3, [waiting(1), waiting(2)])
    assert (len(given), cleared, stock.remaining) == (2, [], 1)


def test_only_a_combo_line_can_wait_for_a_gift():
    items = {"fries": Item("fries", "Fries", "single", "4.50", False, None)}
    with pytest.raises(domain.WaitlistNotAllowed):
        domain.units_needed([("fries", 1, None, True)], items)


def place(lines, gifts, wait=True):
    """domain.place_order for one customer, with plenty of every item.
    Returns the order and its batches."""
    items = {"soda": Item("soda", "Soda", "single", "5.00", False, None),
             "set": Item("set", "Set", "combo", "9.00", False, None, {"soda": 1},
                         gifts={"sticker": 1}),
             "duo": Item("duo", "Duo", "combo", "9.00", False, None, {"soda": 1},
                         gifts={"sticker": 1, "badge": 2})}
    wanted = [(item_id, qty, None, wait) for item_id, qty in lines]
    batches = [domain.Batch("b", "soda", datetime.now(timezone.utc) - timedelta(hours=1), 50, 50)]
    units = domain.units_needed(wanted, items)
    order = domain.place_order("o1", "u1", wanted, units, items, batches, gifts,
                               datetime.now(timezone.utc))
    return order, {b.id: b for b in batches}


def test_combos_linking_one_gift_take_from_one_stock():
    gifts = {"sticker": Gift("sticker", "Sticker", 2), "badge": Gift("badge", "Badge", 9)}
    order, _ = place([("set", 1), ("duo", 1)], gifts)
    sticker = [b for b in order.bonuses if b.gift_id == "sticker"]
    assert [(b.combo_id, b.included) for b in sticker] == [("set", True), ("duo", True)]
    assert gifts["sticker"].remaining == 0


def test_a_unit_gets_the_gifts_left_and_waits_only_for_the_missing_ones():
    gifts = {"sticker": Gift("sticker", "Sticker", 0), "badge": Gift("badge", "Badge", 1)}
    order, _ = place([("duo", 1)], gifts)
    rows = sorted((b.gift_id, b.included, b.waiting) for b in order.bonuses)
    assert rows == [("badge", False, True), ("badge", True, False), ("sticker", False, True)]
    assert gifts["badge"].remaining == 0


def test_without_waiting_a_missing_gift_has_just_run_out():
    gifts = {"sticker": Gift("sticker", "Sticker", 0), "badge": Gift("badge", "Badge", 5)}
    order, _ = place([("duo", 1)], gifts, wait=False)
    assert not any(b.waiting for b in order.bonuses)
    assert sum(b.included for b in order.bonuses) == 2               # both badges


def test_a_returned_gift_goes_to_the_line_of_that_gift_only():
    gifts = {"sticker": Gift("sticker", "Sticker", 1), "badge": Gift("badge", "Badge", 0)}
    order, batches = place([("set", 1)], gifts, wait=False)
    domain.give_back(order, batches, gifts)
    badge_waiter = Bonus("duo", "badge", False, waiting=True, id=7)
    sticker_waiter = Bonus("duo", "sticker", False, waiting=True, id=8)
    given = domain.hand_out_returned(order, gifts, [badge_waiter, sticker_waiter])
    assert given == [sticker_waiter] and badge_waiter.waiting
    assert (gifts["sticker"].remaining, gifts["badge"].remaining) == (0, 0)


def test_leaving_twice_or_after_a_gift_changes_nothing():
    bonus = waiting(1)
    bonus.take_gift()
    bonus.leave()
    assert (bonus.included, bonus.waiting) == (True, False)


# ---------- use cases (in memory) ----------

class GiftShop(Shop):
    """The demo shop with its 3 Hero stickers already given to alice's first
    three orders, a Snack Set that comes with the same sticker, and three
    more customers."""
    def __init__(self):
        super().__init__()
        self.service.add_menu_item("combo-snack-set", "Snack Set", "combo", "16.50", None, None,
                                   [{"itemId": "burger-hero", "qty": 1}], None,
                                   gift_links=[{"giftId": "gift-hero-sticker", "qty": 1}])
        for name in ("bob", "carol", "dave"):
            self.repo.data["users"][name] = {"id": f"u-{name}", "username": name,
                                             "password_hash": "", "role": "customer"}
        self.alice = [self.order(f"a{n}") for n in range(3)]

    def wait(self, user, key="w", combo="combo-hero-set"):
        lines = [{"itemId": combo, "qty": 1, "waitForGift": True}]
        return self.service.place_order(f"u-{user}", key, lines).value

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
    assert menu["combo-hero-set"]["gifts"] == [{
        "giftId": "gift-hero-sticker", "name": "Hero sticker", "qty": 1, "remaining": 0,
        "waiting": 2, "clearedOnRestock": False}]
    assert bob["bonus"][0]["giftName"] == "Hero sticker"


def test_combos_with_the_same_gift_share_its_stock_and_its_line(shop):
    bob = shop.wait("bob", combo="combo-snack-set")
    carol = shop.wait("carol")                                  # a Hero Set, after bob
    assert bonus_ahead(shop, "carol", carol) == 1
    menu = {i["id"]: i for i in shop.service.get_menu()["items"]}
    assert menu["combo-snack-set"]["gifts"] == menu["combo-hero-set"]["gifts"]
    shop.service.cancel_order("u-alice", shop.alice[0])         # a Hero Set gives its gift back
    assert shop.bonus("bob", bob["orderId"])["included"]        # to the Snack Set, first in line
    assert bonus_ahead(shop, "carol", carol) == 0
    shop.service.add_gift_stock("gift-hero-sticker", 1)
    assert shop.bonus("carol", carol["orderId"])["included"]
    assert shop.gifts() == 0


def bonus_ahead(shop, user, order):
    return shop.bonus(user, order["orderId"])["ahead"]


def test_a_combo_with_several_gifts(shop):
    shop.service.add_gift("gift-badge", "Badge", 1, False)
    shop.service.add_menu_item("combo-deluxe", "Deluxe", "combo", "25.00", None, None,
                               [{"itemId": "burger-hero", "qty": 1}], None,
                               gift_links=[{"giftId": "gift-hero-sticker", "qty": 1},
                                           {"giftId": "gift-badge", "qty": 2}])
    out = shop.wait("bob", combo="combo-deluxe")
    rows = sorted((b["giftName"], b["included"], b["waiting"]) for b in out["bonus"])
    assert rows == [("Badge", False, True), ("Badge", True, False), ("Hero sticker", False, True)]
    menu = {i["id"]: i for i in shop.service.get_menu()["items"]}
    assert (menu["combo-deluxe"]["bonusRemaining"], menu["combo-deluxe"]["bonusAvailable"]) == (0, False)
    stocked = shop.service.add_gift_stock("gift-badge", 3)      # 1 to bob's second badge
    assert (stocked["toWaitlist"], stocked["toStock"], stocked["remaining"]) == (1, 2, 2)
    waits = shop.service.my_gift_waitlist("u-bob")["entries"]
    assert [e["giftName"] for e in waits] == ["Hero sticker"]
    with pytest.raises(domain.ComboGiftAmbiguous):              # which gift? use the gift itself
        shop.service.add_bonus_gifts("combo-deluxe", 1)


def test_staff_manage_gifts(shop):
    shop.service.add_gift("gift-cape", "Cape", 2, True)
    with pytest.raises(domain.GiftIdTaken):
        shop.service.add_gift("gift-cape", "Another cape", 0, False)
    with pytest.raises(domain.GiftNotFound):
        shop.service.add_gift_stock("gift-nope", 1)
    with pytest.raises(domain.InvalidItem):                     # links must exist
        shop.service.add_menu_item("c2", "C2", "combo", "9.00", None, None,
                                   [{"itemId": "burger-hero", "qty": 1}], None,
                                   gift_links=[{"giftId": "gift-nope", "qty": 1}])
    gifts = {g["giftId"]: g for g in shop.service.list_gifts()["gifts"]}
    assert (gifts["gift-cape"]["remaining"], gifts["gift-cape"]["clearWaitlistOnRestock"]) == (2, True)
    assert gifts["gift-hero-sticker"]["nextRelease"] is None


def test_a_combo_made_the_older_way_gets_a_gift_of_its_own(shop):
    shop.service.add_menu_item("duo", "Duo", "combo", "9.00", None, None,
                               [{"itemId": "drink-blue-soda", "qty": 1}], 2)
    gifts = {g["giftId"]: g for g in shop.service.list_gifts()["gifts"]}
    assert (gifts["gift-duo"]["name"], gifts["gift-duo"]["remaining"]) == ("Duo gift", 2)
    shop.service.add_gift("gift-trio", "Trio gift", 0, False)
    with pytest.raises(domain.GiftIdTaken):                     # its gift id is already used
        shop.service.add_menu_item("trio", "Trio", "combo", "9.00", None, None,
                                   [{"itemId": "drink-blue-soda", "qty": 1}], 2)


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


def test_a_gift_that_clears_its_line_on_restock(shop):
    shop.service.add_menu_item("duo", "Duo", "combo", "9.00", None, None,
                               [{"itemId": "drink-blue-soda", "qty": 1}], 0,
                               clear_waitlist_on_restock=True)
    bob = shop.service.place_order("u-bob", "d", [{"itemId": "duo", "qty": 1,
                                                    "waitForGift": True}]).value
    out = shop.service.add_bonus_gifts("duo", 2)
    assert (out["toWaitlist"], out["toStock"], out["waitlistCleared"]) == (0, 2, True)
    assert shop.service.get_order("u-bob", bob["orderId"])["bonus"][0]["waiting"] is False
    menu = {i["id"]: i for i in shop.service.get_menu()["items"]}
    assert (menu["duo"]["bonusRemaining"], menu["duo"]["gifts"][0]["waiting"]) == (2, 0)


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
