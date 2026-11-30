# Unit tests for the business rules in app/domain.py.
# Plain Python objects only: no database, no web framework.
# Run from the project root: python -m pytest -q tests/test_domain.py
from datetime import datetime, timedelta, timezone
import pytest
from app.domain import (Batch, Gift, Item, Order, ComboGiftAmbiguous, only_gift,
                        units_with_gifts, BatchNotAllowed, InvalidItem,
                        InvalidTransition, NotACombo, OrderNotAdvanceable, OrderNotCancellable, PerOrderLimit,
                        SoldOut, UnknownItem, available, charge_for, check_per_order_limits,
                        check_takes_bonus_gifts, give_back, new_batch, new_menu_item, next_release, schedule_bonus_gifts, BonusRelease,
                        place_order, refund_for, units_needed,
                        PENDING_PAYMENT, PAID, FAILED, EXPIRED, CANCELLED, REFUNDED)

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)

# The demo menu: burger (limited, max 2 per order), soda (limited), fries (unlimited),
# and the Hero Set combo = 1 burger + 1 soda, with a sticker as its gift.
ITEMS = {
    "burger": Item("burger", "Hero Burger", "single", "14.00", True, 2),
    "soda": Item("soda", "Blue Soda", "single", "5.50", True, None),
    "fries": Item("fries", "Fries", "single", "4.50", False, None),
    "set": Item("set", "Hero Set", "combo", "19.00", False, None, {"burger": 1, "soda": 1},
                gifts={"sticker": 1}),
}


def order(wanted, batches, gifts):
    """Run the domain's place_order on the demo menu."""
    units = units_needed(wanted, ITEMS)
    return place_order("ord_1", "u-alice", wanted, units, ITEMS, batches, gifts, NOW)


# ---------- expanding combos and per-order limits ----------

def test_combo_expands_into_its_items():
    assert units_needed([("set", 2), ("soda", 1)], ITEMS) == {"burger": 2, "soda": 3}


def test_unknown_item_is_rejected():
    with pytest.raises(UnknownItem):
        units_needed([("pizza", 1)], ITEMS)


def test_per_order_limit_on_single_item():
    with pytest.raises(PerOrderLimit):
        check_per_order_limits(units_needed([("burger", 3)], ITEMS), ITEMS)


def test_per_order_limit_counts_items_inside_combos():
    # 2 burgers alone + 1 burger inside the combo = 3 > limit 2
    with pytest.raises(PerOrderLimit):
        check_per_order_limits(units_needed([("burger", 2), ("set", 1)], ITEMS), ITEMS)


def test_order_at_the_limit_is_allowed():
    check_per_order_limits(units_needed([("burger", 1), ("set", 1)], ITEMS), ITEMS)


# ---------- taking units from batches ----------

def test_units_come_from_the_earliest_batch():
    early = Batch("b1", "burger", NOW, 10, 10)
    late = Batch("b2", "burger", NOW, 6, 6)
    placed = order([("burger", 2)], [early, late], {})
    assert [(c.batch_id, c.qty) for c in placed.claims] == [("b1", 2)]
    assert (early.remaining, late.remaining) == (8, 6)


def test_units_can_span_two_batches():
    early = Batch("b1", "burger", NOW, 10, 1)
    late = Batch("b2", "burger", NOW, 6, 6)
    placed = order([("burger", 2)], [early, late], {})
    assert [(c.batch_id, c.qty) for c in placed.claims] == [("b1", 1), ("b2", 1)]
    assert (early.remaining, late.remaining) == (0, 5)


def test_sold_out_leaves_all_stock_untouched():
    burgers = Batch("b1", "burger", NOW, 10, 5)
    sodas = Batch("s1", "soda", NOW, 10, 0)
    gifts = {"sticker": Gift("sticker", "Sticker", 3)}
    with pytest.raises(SoldOut):
        order([("set", 1)], [burgers, sodas], gifts)
    assert (burgers.remaining, sodas.remaining, gifts["sticker"].remaining) == (5, 0, 3)


def test_limited_item_with_no_released_batch_is_sold_out():
    with pytest.raises(SoldOut):
        order([("burger", 1)], [], {})


def test_unlimited_item_needs_no_batch():
    placed = order([("fries", 3)], [], {})
    assert placed.claims == []
    assert str(placed.total) == "13.50"


def test_new_order_waits_for_payment_and_has_a_total():
    placed = order([("set", 1), ("soda", 1)],
                   [Batch("b1", "burger", NOW, 10, 10), Batch("s1", "soda", NOW, 10, 10)], {})
    assert placed.status == PENDING_PAYMENT
    assert str(placed.total) == "24.50"


# ---------- bonus gifts ----------

def test_combo_gets_a_gift_while_gifts_last():
    gifts = {"sticker": Gift("sticker", "Sticker", 3)}
    placed = order([("set", 1)], [Batch("b1", "burger", NOW, 10, 10),
                                  Batch("s1", "soda", NOW, 10, 10)], gifts)
    assert [b.included for b in placed.bonuses] == [True]
    assert gifts["sticker"].remaining == 2


def test_combo_still_sells_when_gifts_run_out():
    gifts = {"sticker": Gift("sticker", "Sticker", 0)}
    placed = order([("set", 1)], [Batch("b1", "burger", NOW, 10, 10),
                                  Batch("s1", "soda", NOW, 10, 10)], gifts)
    assert [b.included for b in placed.bonuses] == [False]
    assert placed.status == PENDING_PAYMENT


def test_gifts_are_given_one_per_combo_unit():
    gifts = {"sticker": Gift("sticker", "Sticker", 1)}
    placed = order([("set", 2)], [Batch("b1", "burger", NOW, 10, 10),
                                  Batch("s1", "soda", NOW, 10, 10)], gifts)
    assert [b.included for b in placed.bonuses] == [True, False]
    assert gifts["sticker"].remaining == 0


# ---------- cancelling ----------

def test_cancel_gives_units_and_gift_back():
    burgers, sodas = Batch("b1", "burger", NOW, 10, 10), Batch("s1", "soda", NOW, 10, 10)
    gifts = {"sticker": Gift("sticker", "Sticker", 3)}
    placed = order([("set", 1)], [burgers, sodas], gifts)
    assert placed.cancel() is True
    give_back(placed, {"b1": burgers, "s1": sodas}, gifts)
    assert (burgers.remaining, sodas.remaining, gifts["sticker"].remaining) == (10, 10, 3)
    assert placed.status == CANCELLED


def test_cancelling_twice_gives_nothing_back_the_second_time():
    placed = order([("fries", 1)], [], {})
    assert placed.cancel() is True
    assert placed.cancel() is False


def test_failed_or_expired_orders_cannot_be_cancelled():
    for status in (FAILED, EXPIRED, REFUNDED):
        with pytest.raises(OrderNotCancellable):
            order_in(status).cancel()


# ---------- the payment lifecycle ----------

def order_in(status, charge_id=None):
    """An order of 1 fries that is already in the given status."""
    placed = order([("fries", 1)], [], {})
    placed.status, placed.charge_id = status, charge_id
    return placed


def test_only_a_waiting_order_may_be_charged():
    assert order_in(PENDING_PAYMENT).may_be_charged
    for status in (PAID, FAILED, EXPIRED, CANCELLED, REFUNDED):
        assert not order_in(status).may_be_charged


def test_charge_makes_a_waiting_order_paid():
    placed = order_in(PENDING_PAYMENT)
    placed.mark_paid("ch_1")
    assert (placed.status, placed.charge_id, placed.owes_refund) == (PAID, "ch_1", False)


def test_a_second_charge_is_refused():
    paid = order_in(PAID, "ch_1")
    with pytest.raises(InvalidTransition):
        paid.mark_paid("ch_2")


def test_cancelling_a_paid_order_owes_a_refund():
    paid = order_in(PAID, "ch_1")
    assert paid.cancel() is True                     # units go back too
    assert paid.status == CANCELLED and paid.owes_refund


def test_charge_after_cancel_is_kept_as_a_refund_owed():
    # The customer cancelled while the worker was charging: the money came
    # in for an order that will not go ahead, so it must be paid back.
    cancelled = order_in(CANCELLED)
    cancelled.mark_paid("ch_1")
    assert cancelled.status == CANCELLED and cancelled.owes_refund


def test_charge_after_expiry_is_kept_as_a_refund_owed():
    expired = order_in(EXPIRED)
    expired.mark_paid("ch_1")
    assert expired.status == EXPIRED and expired.owes_refund


def test_failed_charge_gives_units_back_once():
    placed = order_in(PENDING_PAYMENT)
    assert placed.mark_failed() is True
    assert placed.status == FAILED


def test_failed_charge_after_cancel_gives_nothing_back_again():
    for status in (CANCELLED, EXPIRED):
        ended = order_in(status)
        assert ended.mark_failed() is False
        assert ended.status == status


def test_paid_order_cannot_fail():
    with pytest.raises(InvalidTransition):
        order_in(PAID, "ch_1").mark_failed()


def test_order_expires_only_after_its_payment_window():
    placed = order_in(PENDING_PAYMENT)
    assert not placed.is_overdue(NOW)
    with pytest.raises(InvalidTransition):
        placed.expire(NOW)
    later = placed.payment_due_by + timedelta(seconds=1)
    placed.expire(later)
    assert placed.status == EXPIRED


def test_paid_order_never_expires():
    paid = order_in(PAID, "ch_1")
    later = paid.payment_due_by + timedelta(hours=1)
    assert not paid.is_overdue(later)
    with pytest.raises(InvalidTransition):
        paid.expire(later)


def test_refund_ends_the_order_as_refunded():
    cancelled = order_in(CANCELLED, "ch_1")
    cancelled.mark_refunded()
    assert cancelled.status == REFUNDED and not cancelled.owes_refund


def test_nothing_to_refund_without_a_charge():
    with pytest.raises(InvalidTransition):
        order_in(CANCELLED).mark_refunded()
    with pytest.raises(InvalidTransition):
        order_in(PAID, "ch_1").mark_refunded()       # still going ahead


def test_failed_refund_flags_the_order_for_a_person():
    cancelled = order_in(CANCELLED, "ch_1")
    cancelled.flag_for_attention()
    assert cancelled.needs_attention and cancelled.status == CANCELLED


def test_order_with_an_unknown_payment_can_be_flagged():
    failed = order_in(FAILED)                      # no charge known, but maybe one exists
    failed.flag_for_attention()
    assert failed.needs_attention


def test_an_order_going_ahead_is_never_flagged():
    for status in (PENDING_PAYMENT, PAID):
        with pytest.raises(InvalidTransition):
            order_in(status, "ch_1").flag_for_attention()


def test_giving_up_after_a_decline_closes_the_charge():
    entry = charge_for(order_in(PENDING_PAYMENT), "req_1")
    assert entry.give_up_charging(declined=True) is False
    assert entry.status == "FAILED"


def test_giving_up_without_an_answer_keeps_checking():
    entry = charge_for(order_in(PENDING_PAYMENT), "req_1")
    entry.attempts = 5
    assert entry.give_up_charging(declined=False) is True
    assert (entry.status, entry.attempts) == ("PENDING", 0)


def test_new_order_is_ready_after_the_preparation_time():
    placed = order([("fries", 1)], [], {})
    assert placed.ready_estimate == NOW + timedelta(minutes=15)


def test_pickup_steps_go_one_at_a_time():
    placed = order_in(PAID, "ch_1")
    for expected in ("PREPARING", "READY", "PICKED_UP"):
        placed.advance()
        assert placed.status == expected


def test_only_a_paid_order_on_its_way_can_advance():
    for status in (PENDING_PAYMENT, FAILED, EXPIRED, CANCELLED, REFUNDED, "PICKED_UP"):
        with pytest.raises(OrderNotAdvanceable):
            order_in(status).advance()


def test_no_cancelling_once_the_kitchen_has_started():
    for status in ("PREPARING", "READY", "PICKED_UP"):
        with pytest.raises(OrderNotCancellable):
            order_in(status, "ch_1").cancel()


def test_outbox_entries_use_one_key_per_order_and_kind():
    paid = order_in(PAID, "ch_1")
    charge, refund = charge_for(paid, "req_1"), refund_for(paid, "req_1")
    assert charge.idempotency_key == "charge-ord_1"
    assert refund.idempotency_key == "refund-ord_1"
    assert charge.payload == {"amount": "4.50", "currency": "CAD"}
    assert refund.payload["chargeId"] == "ch_1"


# ---------- menu availability and staff rules ----------

def test_combo_availability_is_its_scarcest_component():
    batches = [Batch("b1", "burger", NOW, 10, 7), Batch("s1", "soda", NOW, 10, 3)]
    assert available(ITEMS["set"], ITEMS, batches) == 3


def test_unlimited_item_has_no_availability_number():
    assert available(ITEMS["fries"], ITEMS, []) is None


def test_new_batch_for_limited_single_item():
    batch = new_batch("b9", ITEMS["burger"], NOW, 5)
    assert (batch.item_id, batch.quantity, batch.remaining) == ("burger", 5, 5)


def test_new_batch_refused_for_a_combo():
    with pytest.raises(BatchNotAllowed):
        new_batch("b9", ITEMS["set"], NOW, 5)


def test_new_batch_refused_for_an_unlimited_item():
    with pytest.raises(BatchNotAllowed):
        new_batch("b9", ITEMS["fries"], NOW, 5)


# ---------- staff adding items and combos ----------

def new_combo(components, **changes):
    fields = dict(item_id="duo", name="Duo", kind="combo", price="9.50", limited=None,
                  per_order_limit=None, components=components, bonus_gifts=2, items=ITEMS)
    fields.update(changes)
    return new_menu_item(**fields)


def test_new_combo_with_its_gifts():
    combo, gifts = new_combo([("soda", 2)])
    assert combo.is_combo and combo.components == {"soda": 2}
    assert (gifts.id, gifts.name, gifts.remaining) == ("gift-duo", "Duo gift", 2)
    assert combo.gifts == {"gift-duo": 1}


def test_new_limited_single_item_has_no_stock_until_a_batch_is_added():
    item, gifts = new_menu_item("cake", "Cake", "single", "6.00", True, 1, [], None, ITEMS)
    assert item.limited and gifts is None
    assert available(item, {**ITEMS, "cake": item}, []) == 0


def test_combo_needs_components():
    with pytest.raises(InvalidItem):
        new_combo([])


def test_combo_cannot_contain_a_combo():
    with pytest.raises(InvalidItem):
        new_combo([("set", 1)])


def test_combo_components_must_exist():
    with pytest.raises(InvalidItem):
        new_combo([("pizza", 1)])


def test_combo_lists_each_component_once():
    with pytest.raises(InvalidItem):
        new_combo([("soda", 1), ("soda", 1)])


def test_combo_has_no_per_order_limit_of_its_own():
    with pytest.raises(InvalidItem):
        new_combo([("soda", 1)], per_order_limit=2)


def test_single_item_cannot_have_components():
    with pytest.raises(InvalidItem):
        new_menu_item("x", "X", "single", "1.00", False, None, [("soda", 1)], None, ITEMS)


def test_price_must_be_above_zero():
    with pytest.raises(InvalidItem):
        new_combo([("soda", 1)], price="0.00")


def test_only_combos_take_bonus_gifts():
    check_takes_bonus_gifts(ITEMS["set"])
    with pytest.raises(NotACombo):
        check_takes_bonus_gifts(ITEMS["burger"])


# ---------- when the next batch (or the next gifts) come ----------

LATER, MUCH_LATER = NOW + timedelta(hours=2), NOW + timedelta(days=1)


def test_single_item_shows_its_earliest_upcoming_batch():
    upcoming = [Batch("b3", "burger", MUCH_LATER, 5, 5), Batch("b2", "burger", LATER, 5, 5)]
    assert next_release(ITEMS["burger"], upcoming, []) == LATER


def test_unlimited_item_or_no_upcoming_batch_has_no_next_release():
    assert next_release(ITEMS["fries"], [], []) is None
    assert next_release(ITEMS["burger"], [], []) is None


def test_combo_shows_the_next_release_of_its_gift_not_its_items_batches():
    upcoming = [Batch("b2", "burger", LATER, 5, 5)]           # burgers come back sooner
    releases = [BonusRelease(2, "sticker", MUCH_LATER, 3), BonusRelease(1, "other", LATER, 3)]
    assert next_release(ITEMS["set"], upcoming, releases) == MUCH_LATER   # not "other"


def test_a_made_release_does_not_count():
    done = BonusRelease(1, "sticker", LATER, 3, released_at=LATER)
    assert next_release(ITEMS["set"], [], [done]) is None


def test_gift_stock_for_now_or_the_past_is_added_at_once():
    sticker = Gift("sticker", "Sticker", 0)
    assert schedule_bonus_gifts(sticker, 3, None, NOW) is None
    assert schedule_bonus_gifts(sticker, 3, NOW - timedelta(minutes=1), NOW) is None
    later = schedule_bonus_gifts(sticker, 3, LATER, NOW)
    assert (later.gift_id, later.release_at, later.quantity) == ("sticker", LATER, 3)


def test_adding_gifts_through_a_combo_needs_exactly_one_gift():
    assert only_gift(ITEMS["set"]) == "sticker"
    two = Item("two", "Two", "combo", "9.00", False, None, {"soda": 1}, gifts={"a": 1, "b": 1})
    with pytest.raises(ComboGiftAmbiguous):
        only_gift(two)
    with pytest.raises(NotACombo):
        only_gift(ITEMS["burger"])


def test_a_combo_comes_with_all_its_gifts_while_each_lasts():
    combo = Item("two", "Two", "combo", "9.00", False, None, {"soda": 1},
                 gifts={"a": 2, "b": 1})
    gifts = {"a": Gift("a", "A", 5), "b": Gift("b", "B", 4)}
    assert units_with_gifts(combo, gifts) == 2             # 5 // 2 of A
