# Tests for combo choices (the optional `choices` field on order lines) and
# for its backward compatibility: a request written before choices existed
# must mean exactly what it meant then.
# Run from the project root: python -m pytest -q tests/test_choices.py
from datetime import datetime, timedelta, timezone
import pytest
from app import domain
from app.domain import Batch, Gift, Item
from app.memory_repository import MemoryRepository
from app.service import OrderService

SET = Item("set", "Hero Set", "combo", "19.00", False, None,
           {"burger": 1, "soda": 1}, choices={"drink": ["soda", "lemonade"]})
ITEMS = {"burger": Item("burger", "Hero Burger", "single", "14.00", True, 2),
         "soda": Item("soda", "Blue Soda", "single", "5.50", True, None),
         "lemonade": Item("lemonade", "Lemonade", "single", "6.00", True, None),
         "fries": Item("fries", "Fries", "single", "4.50", False, None),
         "set": SET}


# ---------- domain ----------

def test_a_combo_without_choices_uses_its_defaults():
    assert domain.units_needed([("set", 2)], ITEMS) == {"burger": 2, "soda": 2}


def test_a_choice_replaces_the_default_of_its_slot():
    wanted = [("set", 2, {"drink": "lemonade"}), ("soda", 1)]
    assert domain.units_needed(wanted, ITEMS) == {"burger": 2, "lemonade": 2, "soda": 1}


def test_choosing_an_item_the_slot_does_not_offer_is_refused():
    for chosen in ({"drink": "fries"}, {"side": "fries"}):
        with pytest.raises(domain.InvalidChoice):
            domain.units_needed([("set", 1, chosen)], ITEMS)


def test_a_single_item_has_no_choices():
    with pytest.raises(domain.InvalidChoice):
        domain.units_needed([("fries", 1, {"drink": "soda"})], ITEMS)


def test_per_order_limit_counts_the_chosen_items():
    units = domain.units_needed([("set", 3, {"drink": "lemonade"})], ITEMS)
    with pytest.raises(domain.PerOrderLimit):
        domain.check_per_order_limits(units, ITEMS)          # 3 burgers > limit 2


def test_a_combo_is_available_while_any_option_of_a_slot_is():
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    batches = [Batch("b1", "burger", now, 10, 10), Batch("s1", "soda", now, 10, 0),
               Batch("l1", "lemonade", now, 10, 4)]
    assert domain.available(SET, ITEMS, batches) == 4        # soda gone, lemonade left


# ---------- use cases (in memory) ----------

@pytest.fixture
def service():
    an_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    combo = Item("combo-hero-set", "Hero Set", "combo", "19.00", False, None,
                 {"burger-hero": 1, "drink-blue-soda": 1},
                 choices={"drink": ["drink-blue-soda", "drink-lemonade"]},
                    gifts={"gift-hero-sticker": 1})
    repo = MemoryRepository(
        items=[Item("burger-hero", "Hero Burger", "single", "14.00", True, 2),
               Item("drink-blue-soda", "Blue Soda", "single", "5.50", True, None),
               Item("drink-lemonade", "Lemonade", "single", "6.00", True, None), combo],
        batches=[Batch("b-burger-1", "burger-hero", an_hour_ago, 10, 10),
                 Batch("b-soda-1", "drink-blue-soda", an_hour_ago, 10, 10),
                 Batch("b-lemonade-1", "drink-lemonade", an_hour_ago, 10, 10)],
        gifts=[Gift("gift-hero-sticker", "Hero sticker", 3)])
    return OrderService(repo)


def stock(service):
    menu = {i["id"]: i for i in service.get_menu()["items"]}
    return menu["drink-blue-soda"]["available"], menu["drink-lemonade"]["available"]


def test_a_milestone_request_still_orders_the_default_drink(service):
    # The request body exactly as a client written before choices existed sends it.
    out = service.place_order("u-alice", "k1", [{"itemId": "combo-hero-set", "qty": 1}])
    assert out.ok and stock(service) == (9, 10)
    assert out.value["lines"] == [{"itemId": "combo-hero-set", "name": "Hero Set", "qty": 1,
                                   "unitPrice": "19.00", "choices": None, "choiceNames": None}]
    assert [c["itemId"] for c in out.value["claimedUnits"]] == ["burger-hero", "drink-blue-soda"]


def test_choosing_lemonade_takes_a_lemonade(service):
    out = service.place_order("u-alice", "k1", [{"itemId": "combo-hero-set", "qty": 1,
                                                 "choices": {"drink": "drink-lemonade"}}])
    assert out.ok and stock(service) == (10, 9)
    assert out.value["lines"][0]["choices"] == {"drink": "drink-lemonade"}


def test_cancelling_gives_the_chosen_item_back(service):
    out = service.place_order("u-alice", "k1", [{"itemId": "combo-hero-set", "qty": 1,
                                                 "choices": {"drink": "drink-lemonade"}}])
    service.cancel_order("u-alice", out.value["orderId"])
    assert stock(service) == (10, 10)


def test_same_key_with_another_choice_is_a_reuse(service):
    service.place_order("u-alice", "k1", [{"itemId": "combo-hero-set", "qty": 1}])
    out = service.place_order("u-alice", "k1", [{"itemId": "combo-hero-set", "qty": 1,
                                                 "choices": {"drink": "drink-lemonade"}}])
    assert out.code == "IDEMPOTENCY_KEY_REUSED"


def test_an_invalid_choice_is_refused_with_its_code(service):
    out = service.place_order("u-alice", "k1", [{"itemId": "combo-hero-set", "qty": 1,
                                                 "choices": {"drink": "burger-hero"}}])
    assert out.code == "INVALID_CHOICE"
    assert stock(service) == (10, 10)


def test_the_menu_lists_a_combos_choices(service):
    combo = next(i for i in service.get_menu()["items"] if i["id"] == "combo-hero-set")
    assert combo["choices"] == [{"slot": "drink", "default": "drink-blue-soda",
                                 "options": ["drink-blue-soda", "drink-lemonade"],
                                 "optionNames": ["Blue Soda", "Lemonade"]}]
