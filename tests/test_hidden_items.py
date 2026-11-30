# Tests for hiding items and editing combos. Items are hidden, never
# deleted: a hidden item is off the menu and cannot be ordered on its own,
# but the combos that contain it keep selling. Editing a combo adds a new
# combo and hides the old one, in one transaction; old orders keep the old
# combo, and gift waitlists (one per gift) are not touched.
# Domain rules on plain objects, then the use cases in memory, then on
# PostgreSQL (those tests ERASE the database, like test_service.py).
# Run from the project root: python -m pytest -q tests/test_hidden_items.py
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from sqlalchemy import text
from app import domain
from app.config import settings
from app.domain import Item
from app.postgres_repository import PostgresRepository, make_engine
from app.service import OrderService
from test_worker import Shop
import seed


def menu_items(hidden=()):
    items = {
        "burger": Item("burger", "Burger", "single", "14.00", True, 2),
        "soda": Item("soda", "Soda", "single", "5.00", True, None),
        "lemonade": Item("lemonade", "Lemonade", "single", "6.00", True, None),
        "cola": Item("cola", "Cola", "single", "5.00", True, None),
        "set": Item("set", "Set", "combo", "19.00", False, None, {"burger": 1, "soda": 1},
                    choices={"drink": ["soda", "lemonade"]}),
    }
    for item_id in hidden:
        items[item_id].hidden = True
    return items


# ---------- domain ----------

def test_a_hidden_item_cannot_be_ordered_on_its_own():
    with pytest.raises(domain.ItemHidden):
        domain.units_needed([("lemonade", 1)], menu_items(hidden=["lemonade"]))


def test_a_hidden_item_inside_a_combo_still_sells_as_part_or_choice():
    items = menu_items(hidden=["burger", "lemonade"])
    units = domain.units_needed([("set", 1, {"drink": "lemonade"})], items)
    assert units == {"burger": 1, "lemonade": 1}


def test_a_hidden_combo_cannot_be_ordered():
    with pytest.raises(domain.ItemHidden):
        domain.units_needed([("set", 1)], menu_items(hidden=["set"]))


def new_combo(slots=None, components=(("burger", 1), ("soda", 1)), items=None):
    return domain.new_menu_item("duo", "Duo", "combo", "9.00", None, None, list(components),
                                0, items or menu_items(), slots=slots)


def test_a_new_combo_with_a_choice():
    combo, _ = new_combo(slots=[("drink", "soda", ["soda", "lemonade", "cola"])])
    assert combo.choices == {"drink": ["soda", "lemonade", "cola"]}


@pytest.mark.parametrize("slots", [
    [("drink", "cola", ["lemonade"])],                         # default not a component
    [("drink", "soda", ["soda"])],                             # nothing to choose
    [("drink", "soda", ["lemonade", "lemonade"])],             # an option twice
    [("drink", "soda", ["set"])],                              # a combo as an option
    [("drink", "soda", ["nope"])],                             # no such item
    [("drink", "soda", ["cola"]), ("drink", "burger", ["cola"])],   # one name twice
    [("drink", "soda", ["cola"]), ("side", "soda", ["lemonade"])],  # one default twice
])
def test_choices_that_do_not_make_sense_are_refused(slots):
    with pytest.raises(domain.InvalidItem):
        new_combo(slots=slots)


def test_a_new_combo_may_not_use_hidden_items():
    hidden = menu_items(hidden=["soda", "cola"])
    with pytest.raises(domain.InvalidItem):
        new_combo(items=hidden)                                 # a hidden component
    with pytest.raises(domain.InvalidItem):
        new_combo(components=[("burger", 1), ("lemonade", 1)], items=hidden,
                  slots=[("drink", "lemonade", ["cola"])])      # a hidden option


def test_combos_using_an_item_say_how():
    items = menu_items()
    assert [(c.id, how) for c, how in domain.combos_using("lemonade", items)] == [("set", "slot")]
    assert [(c.id, how) for c, how in domain.combos_using("soda", items)] == [("set", "slot")]
    assert [(c.id, how) for c, how in domain.combos_using("burger", items)] == [("set", "fixed")]
    assert domain.combos_using("cola", items) == []
    assert domain.combos_using("burger", menu_items(hidden=["set"])) == []   # off the menu


def test_only_a_combo_on_the_menu_can_be_edited_and_it_stays_a_combo():
    items = menu_items()
    domain.check_replaceable(items["set"], "combo")
    with pytest.raises(domain.NotACombo):
        domain.check_replaceable(items["burger"], "combo")
    with pytest.raises(domain.ItemHidden):
        domain.check_replaceable(menu_items(hidden=["set"])["set"], "combo")
    with pytest.raises(domain.InvalidItem):
        domain.check_replaceable(items["set"], "single")


# ---------- use cases (in memory) ----------

HERO_PARTS = [{"itemId": "burger-hero", "qty": 1}, {"itemId": "drink-blue-soda", "qty": 1}]
STICKER = [{"giftId": "gift-hero-sticker", "qty": 1}]
DRINK = [{"slot": "drink", "default": "drink-blue-soda", "options": ["drink-lemonade"]}]


class HideShop(Shop):
    """The demo shop with a Lemonade too, and more customers."""
    def __init__(self):
        super().__init__()
        self.service.add_menu_item("drink-lemonade", "Lemonade", "single", "6.00", False,
                                   None, None, None)
        for name in ("bob", "carol"):
            self.repo.data["users"][name] = {"id": f"u-{name}", "username": name,
                                             "password_hash": "", "role": "customer"}

    def menu(self, include_hidden=False):
        return {i["id"]: i for i in self.service.get_menu(include_hidden)["items"]}

    def buy(self, user, item_id, key, **line):
        return self.service.place_order(f"u-{user}", key,
                                        [{"itemId": item_id, "qty": 1, **line}])

    def replace(self, new_id="combo-hero-set-2", slots=DRINK, **extra):
        return self.service.replace_combo("combo-hero-set", new_id, "Hero Set", "combo",
                                          "20.00", None, None, HERO_PARTS, None,
                                          gift_links=STICKER, slots=slots, **extra)


@pytest.fixture
def shop():
    return HideShop()


def test_hiding_takes_an_item_off_the_menu_but_not_out_of_its_combos(shop):
    out = shop.service.set_item_hidden("drink-blue-soda", True)
    assert out["hidden"] is True
    assert out["usedByCombos"] == [{"comboId": "combo-hero-set", "name": "Hero Set",
                                    "usedAs": "fixed"}]
    assert "drink-blue-soda" not in shop.menu()
    assert shop.menu(include_hidden=True)["drink-blue-soda"]["hidden"] is True
    assert shop.buy("alice", "drink-blue-soda", "k1").code == "ITEM_HIDDEN"
    assert shop.buy("alice", "combo-hero-set", "k2").ok           # the combo still sells
    combo = shop.menu()["combo-hero-set"]
    assert [c["name"] for c in combo["components"]] == ["Hero Burger", "Blue Soda"]
    shop.service.set_item_hidden("drink-blue-soda", False)        # and back on the menu
    assert shop.buy("alice", "drink-blue-soda", "k3").ok


def test_hiding_an_unknown_item_is_404(shop):
    with pytest.raises(domain.ItemNotFound):
        shop.service.set_item_hidden("nope", True)


def test_editing_a_combo_adds_the_new_one_and_hides_the_old(shop):
    new = shop.replace()
    assert (new["id"], new["price"], new["hidden"]) == ("combo-hero-set-2", "20.00", False)
    assert new["choices"][0]["options"] == ["drink-blue-soda", "drink-lemonade"]
    menu = shop.menu()
    assert "combo-hero-set" not in menu and "combo-hero-set-2" in menu
    assert shop.buy("alice", "combo-hero-set", "k1").code == "ITEM_HIDDEN"
    out = shop.buy("alice", "combo-hero-set-2", "k2", choices={"drink": "drink-lemonade"})
    assert out.ok and out.value["lines"][0]["choiceNames"] == {"drink": "Lemonade"}


def test_an_old_order_still_shows_after_its_combo_was_replaced(shop):
    order_id = shop.order()
    shop.replace()
    order = shop.service.get_order("u-alice", order_id)
    assert order["lines"][0]["itemId"] == "combo-hero-set"
    assert order["lines"][0]["name"] == "Hero Set"
    assert order["bonus"][0]["giftName"] == "Hero sticker"
    shop.service.cancel_order("u-alice", order_id)              # and can still be cancelled
    sticker = shop.service.list_gifts()["gifts"][0]
    assert (shop.menu()["burger-hero"]["available"], sticker["remaining"]) == (10, 3)


def test_a_failed_edit_changes_nothing(shop):
    with pytest.raises(domain.ItemIdTaken):
        shop.replace(new_id="burger-hero")                       # the new id is taken
    with pytest.raises(domain.InvalidItem):
        shop.replace(slots=[{"slot": "drink", "default": "drink-blue-soda",
                             "options": ["burger-hero", "combo-hero-set"]}])
    assert shop.menu()["combo-hero-set"]["hidden"] is False      # still on the menu


def test_only_a_combo_on_the_menu_can_be_edited(shop):
    shop.replace()
    with pytest.raises(domain.ItemHidden):
        shop.replace(new_id="combo-hero-set-3")                  # already replaced
    with pytest.raises(domain.ItemNotFound):
        shop.service.replace_combo("nope", "x", "X", "combo", "9.00", None, None,
                                   HERO_PARTS, None)
    with pytest.raises(domain.NotACombo):
        shop.service.replace_combo("burger-hero", "x", "X", "combo", "9.00", None, None,
                                   HERO_PARTS, None)


def test_an_edit_may_not_use_hidden_items(shop):
    shop.service.set_item_hidden("drink-lemonade", True)
    with pytest.raises(domain.InvalidItem):
        shop.replace()                                           # Lemonade as an option
    assert shop.menu()["combo-hero-set"]["hidden"] is False


def test_a_hidden_option_kept_in_its_combo_can_still_be_chosen(shop):
    shop.replace()
    out = shop.service.set_item_hidden("drink-lemonade", True)
    assert out["usedByCombos"][0]["usedAs"] == "slot"
    assert shop.buy("alice", "combo-hero-set-2", "k1", choices={"drink": "drink-lemonade"}).ok
    assert shop.buy("alice", "drink-lemonade", "k2").code == "ITEM_HIDDEN"


def test_the_gift_line_is_not_touched_when_a_combo_is_replaced(shop):
    alice = [shop.order(f"a{n}") for n in range(3)]               # every sticker taken
    bob = shop.buy("bob", "combo-hero-set", "w", waitForGift=True).value
    shop.replace()                                               # links the same sticker
    assert shop.service.get_order("u-bob", bob["orderId"])["bonus"][0]["ahead"] == 0
    carol = shop.buy("carol", "combo-hero-set-2", "w", waitForGift=True).value
    assert carol["bonus"][0]["ahead"] == 1                        # behind bob, one line
    shop.service.cancel_order("u-alice", alice[0])
    assert shop.service.get_order("u-bob", bob["orderId"])["bonus"][0]["included"]
    assert shop.service.get_order("u-carol", carol["orderId"])["bonus"][0]["ahead"] == 0


# ---------- on PostgreSQL ----------

engine = make_engine(settings.database_url)


@pytest.fixture
def pg():
    seed.reset(engine)
    return OrderService(PostgresRepository(engine))


def sql(query):
    with engine.connect() as conn:
        return conn.execute(text(query)).all()


def pg_replace(service, new_id, slots=DRINK, **extra):
    return service.replace_combo("combo-hero-set", new_id, "Hero Set", "combo", "20.00",
                                 None, None, HERO_PARTS, None, gift_links=STICKER,
                                 slots=slots, **extra)


def test_pg_an_edit_is_saved_with_its_choices_and_old_orders_keep_the_old_combo(pg):
    order_id = pg.place_order("u-alice", "k1", [{"itemId": "combo-hero-set", "qty": 1}]
                              ).value["orderId"]
    pg_replace(pg, "combo-hero-set-2",
               slots=[{"slot": "drink", "default": "drink-blue-soda",
                       "options": ["drink-lemonade"]}])
    assert sql("SELECT id, hidden FROM items WHERE id LIKE 'combo-hero-set%' ORDER BY id") == \
        [("combo-hero-set", True), ("combo-hero-set-2", False)]
    out = pg.place_order("u-alice", "k2", [{"itemId": "combo-hero-set-2", "qty": 1,
                                            "choices": {"drink": "drink-lemonade"}}])
    assert out.ok
    old = pg.get_order("u-alice", order_id)
    assert (old["lines"][0]["itemId"], old["lines"][0]["name"]) == ("combo-hero-set",
                                                           "Hero Set (burger + drink)")


def test_pg_a_failed_edit_rolls_back_the_new_combo_too(pg):
    # The new combo is inserted first; its own gift then collides, and the
    # whole transaction rolls back: no new combo, the old one not hidden.
    pg.add_gift("gift-combo-hero-set-2", "Taken", 0, False)
    with pytest.raises(domain.GiftIdTaken):
        pg.replace_combo("combo-hero-set", "combo-hero-set-2", "Hero Set", "combo", "20.00",
                         None, None, HERO_PARTS, 0)
    assert sql("SELECT id, hidden FROM items WHERE id LIKE 'combo-hero-set%'") == \
        [("combo-hero-set", False)]


def test_pg_two_edits_of_one_combo_at_once_make_one_new_combo(pg):
    start = Barrier(2)

    def edit(new_id):
        start.wait()
        try:
            return pg_replace(pg, new_id)["id"]
        except domain.ItemHidden:
            return "ITEM_HIDDEN"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(edit, ["combo-hero-set-a", "combo-hero-set-b"]))
    assert results.count("ITEM_HIDDEN") == 1
    assert len(sql("SELECT id FROM items WHERE id LIKE 'combo-hero-set-%'")) == 1


def test_pg_hiding_while_customers_order_never_fails_with_a_500(pg):
    # A new item, so the demo menu is left as it was for the tests after this one.
    pg.add_menu_item("tea", "Tea", "single", "3.00", False, None, None, None)
    start = Barrier(9)

    def order(n):
        start.wait()
        return pg.place_order("u-alice", f"k{n}", [{"itemId": "tea", "qty": 1}]).code

    def hide():
        start.wait()
        return pg.set_item_hidden("tea", True)["hidden"]
    with ThreadPoolExecutor(max_workers=9) as pool:
        orders = [pool.submit(order, n) for n in range(8)]
        hidden = pool.submit(hide)
        codes = [f.result() for f in orders]
        assert hidden.result() is True
    assert set(codes) <= {None, "ITEM_HIDDEN"}
    assert pg.place_order("u-alice", "late", [{"itemId": "tea", "qty": 1}]).code == \
        "ITEM_HIDDEN"
