# Tests for order rules: "every order needs at least N <category>", counted
# after combos are expanded. Domain rules, then the use cases in memory.
# Run from the project root: python -m pytest -q tests/test_order_rules.py
from datetime import datetime, timedelta, timezone
import pytest
from app import domain
from app.domain import Batch, Gift, Item, OrderRule
from app.memory_repository import MemoryRepository
from app.service import OrderService

ITEMS = {"burger": Item("burger", "Hero Burger", "single", "14.00", True, 2, category="food"),
         "soda": Item("soda", "Blue Soda", "single", "5.50", True, None, category="drink"),
         "fries": Item("fries", "Fries", "single", "4.50", False, None, category="food"),
         "set": Item("set", "Hero Set", "combo", "19.00", False, None, {"burger": 1, "soda": 1})}
ONE_DRINK = OrderRule(1, "drink", 1)


def check(wanted, rules):
    domain.check_order_rules(domain.units_needed(wanted, ITEMS), ITEMS, rules)


# ---------- domain ----------

def test_an_order_without_a_drink_breaks_the_rule():
    with pytest.raises(domain.OrderRuleViolation) as caught:
        check([("burger", 1), ("fries", 1)], [ONE_DRINK])
    assert caught.value.message == "Each order needs at least 1 drink."
    assert caught.value.details == {"category": "drink", "minQty": 1, "counted": 0}


def test_the_drink_inside_a_combo_counts():
    check([("set", 1)], [ONE_DRINK])


def test_a_switched_off_rule_does_not_apply():
    check([("fries", 1)], [OrderRule(1, "drink", 1, active=False)])


def test_the_message_counts_in_plural():
    with pytest.raises(domain.OrderRuleViolation) as caught:
        check([("set", 1)], [OrderRule(1, "food", 2)])
    assert caught.value.message == "Each order needs at least 2 food items."


# ---------- use cases (in memory) ----------

@pytest.fixture
def service():
    an_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    repo = MemoryRepository(
        items=[ITEMS["burger"], ITEMS["soda"], ITEMS["fries"],
               Item("combo-hero-set", "Hero Set", "combo", "19.00", False, None,
                    {"burger": 1, "soda": 1},
                    gifts={"gift-hero-sticker": 1})],
        batches=[Batch("b1", "burger", an_hour_ago, 10, 10),
                 Batch("s1", "soda", an_hour_ago, 10, 10)],
        gifts=[Gift("gift-hero-sticker", "Hero sticker", 3)])
    return OrderService(repo)


def test_staff_rule_refuses_an_order_until_it_is_removed(service):
    rule = service.add_order_rule("drink", 1)
    assert service.order_rules()["rules"] == [rule]
    refused = service.place_order("u-alice", "k1", [{"itemId": "fries", "qty": 1}])
    assert refused.code == "ORDER_RULE_VIOLATION"
    assert refused.value["message"] == "Each order needs at least 1 drink."
    assert service.place_order("u-alice", "k2", [{"itemId": "combo-hero-set", "qty": 1}]).ok
    service.remove_order_rule(int(rule["ruleId"]))
    assert service.order_rules()["rules"] == []
    assert service.place_order("u-alice", "k3", [{"itemId": "fries", "qty": 1}]).ok


def test_removing_an_unknown_rule_is_not_found(service):
    with pytest.raises(domain.OrderRuleNotFound):
        service.remove_order_rule(99)
