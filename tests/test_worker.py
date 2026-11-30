# Tests for the payment worker (app/worker.py) on the in-memory repository,
# with a fake payment provider and a clock the test moves forward, so every
# branch runs in milliseconds and never touches the network.
# Run from the project root: python -m pytest -q tests/test_worker.py
from datetime import datetime, timedelta, timezone
import pytest
from app.domain import Batch, Gift, Item
from app.memory_repository import MemoryRepository
from app.payment import PaymentDeclined, PaymentTimeout, PaymentUnavailable
from app.service import OrderService
from app.worker import LEASE, MAX_ATTEMPTS, Worker, backoff

HERO_SET = [{"itemId": "combo-hero-set", "qty": 1}]


class FakeProvider:
    """Plays MockPay. mode: ok, decline, down, timeout (charge made, answer
    lost), lost (no answer and no charge), timeout_all (charge made, and
    every answer is lost, lookups too), refund_fail.
    during_charge: optional function run while a charge is in flight."""
    def __init__(self):
        self.mode = "ok"
        self.charges, self.refunds = {}, {}      # idempotency key -> id
        self.charge_calls = self.lookups = 0
        self.during_charge = None

    def charge(self, key, amount, currency, request_id):
        self.charge_calls += 1
        if self.during_charge:
            self.during_charge()
        if self.mode == "decline":
            raise PaymentDeclined()
        if self.mode in ("down", "lost"):
            raise PaymentTimeout() if self.mode == "lost" else PaymentUnavailable("503")
        self.charges.setdefault(key, f"ch_{len(self.charges) + 1}")
        if self.mode in ("timeout", "timeout_all"):
            raise PaymentTimeout()
        return self.charges[key]

    def find_charge(self, key, request_id):
        self.lookups += 1
        if self.mode == "down":
            raise PaymentUnavailable("503")
        if self.mode == "timeout_all":
            raise PaymentTimeout()
        return self.charges.get(key)

    def refund(self, key, charge_id, amount, currency, request_id):
        if self.mode in ("down", "refund_fail"):
            raise PaymentUnavailable("503")
        return self.refunds.setdefault(key, f"rf_{len(self.refunds) + 1}")


class Clock:
    def __init__(self):
        self.now = datetime.now(timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


class Shop:
    """The demo menu, the customer service, a fake provider and a worker,
    all sharing one in-memory repository."""
    def __init__(self):
        an_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
        self.repo = MemoryRepository(
            users=[{"id": "u-alice", "username": "alice", "password_hash": "",
                    "role": "customer"}],
            items=[Item("burger-hero", "Hero Burger", "single", "14.00", True, 2),
                   Item("drink-blue-soda", "Blue Soda", "single", "5.50", True, None),
                   Item("combo-hero-set", "Hero Set", "combo", "19.00", False, None,
                        {"burger-hero": 1, "drink-blue-soda": 1},
                    gifts={"gift-hero-sticker": 1})],
            batches=[Batch("b-burger-1", "burger-hero", an_hour_ago, 10, 10),
                     Batch("b-soda-1", "drink-blue-soda", an_hour_ago, 10, 10)],
            gifts=[Gift("gift-hero-sticker", "Hero sticker", 3)])
        self.provider, self.clock = FakeProvider(), Clock()
        self.service = OrderService(self.repo)
        # rng 0.5 -> jitter factor 1.0: waits are exactly 1, 2, 4, 8 s
        self.worker = Worker(self.repo, self.provider, self.clock, rng=lambda: 0.5)

    def order(self, key="k1"):
        return self.service.place_order("u-alice", key, HERO_SET).value["orderId"]

    def order_lines(self, key, lines):
        return self.service.place_order("u-alice", key, lines).value["orderId"]

    def status(self, order_id):
        return self.service.get_order("u-alice", order_id)["status"]

    def stock(self):
        """(burgers on sale, gifts left), as the menu shows them."""
        menu = {i["id"]: i for i in self.service.get_menu()["items"]}
        return menu["burger-hero"]["available"], menu["combo-hero-set"]["bonusRemaining"]

    def flagged(self):
        """Order ids on the staff list of orders needing attention."""
        return [o["orderId"] for o in self.service.orders_needing_attention()["orders"]]

    def run_until_quiet(self, rounds=10):
        """Run the worker, moving the clock past every backoff."""
        for _ in range(rounds):
            self.worker.run_once()
            self.clock.advance(seconds=10)


@pytest.fixture
def shop():
    return Shop()


# ---------- charges ----------

def test_successful_charge_marks_the_order_paid(shop):
    order_id = shop.order()
    shop.worker.run_once()
    assert shop.status(order_id) == "PAID"
    assert shop.stock() == (9, 2)                  # the units stay sold
    shop.run_until_quiet()
    assert shop.provider.charge_calls == 1         # a done entry is never sent again


def test_declined_charge_fails_the_order_and_gives_stock_back(shop):
    shop.provider.mode = "decline"
    order_id = shop.order()
    shop.worker.run_once()
    assert shop.status(order_id) == "FAILED"
    assert shop.stock() == (10, 3)
    shop.run_until_quiet()
    assert shop.provider.charge_calls == 1         # declined is final: no retry


def test_timeout_asks_the_provider_and_does_not_charge_twice(shop):
    shop.provider.mode = "timeout"                 # charged, but the answer is lost
    order_id = shop.order()
    shop.worker.run_once()
    assert shop.status(order_id) == "PAID"
    assert len(shop.provider.charges) == 1


def test_timeout_without_a_charge_is_retried_with_the_same_key(shop):
    shop.provider.mode = "lost"
    order_id = shop.order()
    shop.worker.run_once()
    assert shop.status(order_id) == "PENDING_PAYMENT"
    shop.provider.mode = "ok"
    shop.clock.advance(seconds=1)                  # the first backoff
    shop.worker.run_once()
    assert shop.status(order_id) == "PAID"
    assert list(shop.provider.charges) == [f"charge-{order_id}"]


def test_retries_back_off_then_give_up(shop):
    shop.provider.mode = "down"
    order_id = shop.order()
    waits = [1, 2, 4, 8]                           # seconds before tries 2..5
    shop.worker.run_once()
    for wait in waits:
        shop.clock.advance(seconds=wait - 0.5)
        shop.worker.run_once()                     # too early: nothing is sent
        shop.clock.advance(seconds=0.5)
        shop.worker.run_once()
    assert shop.provider.charge_calls == MAX_ATTEMPTS
    assert shop.status(order_id) == "FAILED"
    assert shop.stock() == (10, 3)


def test_declined_charge_is_never_looked_up(shop):
    shop.provider.mode = "decline"                 # a decline is certain: no money moved
    order_id = shop.order()
    shop.run_until_quiet()
    assert shop.status(order_id) == "FAILED"
    assert shop.provider.lookups == 0 and shop.flagged() == []


def fail_five_tries(shop):
    """Run the worker through the five tries, moving past each backoff."""
    for _ in range(MAX_ATTEMPTS):
        shop.worker.run_once()
        shop.clock.advance(seconds=10)


def test_charge_made_but_never_confirmed_is_found_later_and_refunded(shop):
    shop.provider.mode = "timeout_all"             # charged, but no answer for 5 tries
    order_id = shop.order()
    fail_five_tries(shop)
    assert shop.status(order_id) == "FAILED"       # nobody waits: stock goes back
    assert shop.stock() == (10, 3)
    shop.provider.mode = "ok"
    shop.run_until_quiet()                         # still checking: finds the charge
    assert shop.status(order_id) == "REFUNDED"
    assert shop.provider.charge_calls == MAX_ATTEMPTS     # no charge after giving up
    assert len(shop.provider.charges) == 1 and len(shop.provider.refunds) == 1
    assert shop.stock() == (10, 3)                 # given back once, not twice


def test_charge_never_confirmed_and_never_found_goes_to_staff(shop):
    shop.provider.mode = "timeout_all"             # the provider never answers again
    order_id = shop.order()
    fail_five_tries(shop)
    fail_five_tries(shop)                          # five lookups fail too
    assert shop.status(order_id) == "FAILED"
    assert shop.flagged() == [order_id]
    listed = shop.service.orders_needing_attention()["orders"][0]
    assert listed["chargeId"] is None              # staff check it with the provider


def test_provider_recovering_before_the_last_try_still_pays(shop):
    shop.provider.mode = "down"
    order_id = shop.order()
    shop.worker.run_once()
    shop.clock.advance(seconds=1)
    shop.worker.run_once()                         # 2 failed tries
    shop.provider.mode = "ok"
    shop.run_until_quiet()
    assert shop.status(order_id) == "PAID"


# ---------- jitter ----------

def test_backoff_is_the_base_wait_times_half_to_one_and_a_half():
    for attempts, base in [(1, 1), (2, 2), (3, 4), (4, 8)]:
        assert backoff(attempts, rng=lambda: 0.0).total_seconds() == 0.5 * base
        assert backoff(attempts, rng=lambda: 0.5).total_seconds() == base
        assert backoff(attempts, rng=lambda: 0.999).total_seconds() < 1.5 * base


def test_random_backoff_stays_in_its_range_and_spreads_out():
    waits = [backoff(3).total_seconds() for _ in range(200)]   # base 4 s
    assert all(2.0 <= w < 6.0 for w in waits)
    assert len(set(waits)) > 100                   # not everyone retries at the same time


def test_injected_random_numbers_make_the_retry_time_fixed(shop):
    shop.worker.rng = lambda: 0.25                 # factor 0.75
    shop.provider.mode = "down"
    shop.order()
    shop.worker.run_once()                         # 1st failure: base 1 s -> 0.75 s
    shop.clock.advance(seconds=0.7)
    shop.worker.run_once()
    assert shop.provider.charge_calls == 1         # not yet
    shop.clock.advance(seconds=0.05)
    shop.worker.run_once()
    assert shop.provider.charge_calls == 2         # exactly at 0.75 s


# ---------- expiry and late charges ----------

def test_unpaid_order_expires_and_gives_stock_back(shop):
    shop.provider.mode = "down"
    order_id = shop.order()
    shop.worker.run_once()
    shop.clock.advance(minutes=16)                 # past the 15-minute window
    shop.worker.run_once()
    assert shop.status(order_id) == "EXPIRED"
    assert shop.stock() == (10, 3)


def test_expired_order_is_not_charged_when_the_provider_recovers(shop):
    shop.provider.mode = "down"
    order_id = shop.order()
    shop.worker.run_once()                         # 1 failed try: nothing was charged
    shop.clock.advance(minutes=16)
    shop.worker.run_once()                         # expires
    shop.provider.mode = "ok"
    calls = shop.provider.charge_calls
    shop.run_until_quiet()
    assert shop.provider.charge_calls == calls     # no new charge after expiry
    assert shop.status(order_id) == "EXPIRED"
    assert shop.provider.charges == {} and shop.provider.refunds == {}
    assert shop.stock() == (10, 3)


def test_charge_that_went_through_before_expiry_is_found_and_refunded(shop):
    shop.provider.mode = "timeout_all"             # charged, but we never heard back
    order_id = shop.order()
    shop.worker.run_once()
    assert shop.status(order_id) == "PENDING_PAYMENT"
    shop.clock.advance(minutes=16)
    shop.worker.run_once()                         # expires; the outcome is still unknown
    shop.provider.mode = "ok"
    shop.run_until_quiet()                         # asks, finds the charge, refunds it
    assert shop.provider.charge_calls == 1         # only the very first try charged
    assert shop.status(order_id) == "REFUNDED"
    assert shop.stock() == (10, 3)                 # given back once, not twice
    assert len(shop.provider.refunds) == 1


def test_order_cancelled_before_the_worker_runs_is_never_charged(shop):
    order_id = shop.order()
    shop.service.cancel_order("u-alice", order_id)
    shop.run_until_quiet()
    assert shop.status(order_id) == "CANCELLED"
    assert shop.provider.charge_calls == 0
    assert shop.stock() == (10, 3)


def test_order_cancelled_while_being_charged_is_refunded(shop):
    order_id = shop.order()
    shop.provider.during_charge = lambda: shop.service.cancel_order("u-alice", order_id)
    shop.worker.run_once()                         # the money comes in for a cancelled order
    shop.provider.during_charge = None
    shop.run_until_quiet()
    assert shop.status(order_id) == "REFUNDED"
    assert shop.stock() == (10, 3)


# ---------- refunds ----------

def test_cancelling_a_paid_order_refunds_it(shop):
    order_id = shop.order()
    shop.worker.run_once()
    shop.service.cancel_order("u-alice", order_id)
    assert shop.stock() == (10, 3)
    shop.worker.run_once()
    assert shop.status(order_id) == "REFUNDED"
    assert shop.provider.refunds == {f"refund-{order_id}": "rf_1"}


def test_refund_that_keeps_failing_flags_the_order_for_staff(shop):
    order_id = shop.order()
    shop.worker.run_once()
    shop.provider.mode = "refund_fail"
    shop.service.cancel_order("u-alice", order_id)
    shop.run_until_quiet()
    assert shop.status(order_id) == "CANCELLED"
    assert shop.flagged() == [order_id]


# ---------- crashes ----------

def test_entry_claimed_by_a_crashed_worker_is_sent_after_the_lease(shop):
    order_id = shop.order()
    with shop.repo.unit_of_work() as uow:          # claimed, then the worker "crashes"
        uow.claim_outbox(shop.clock(), LEASE, 5)
    shop.worker.run_once()
    assert shop.status(order_id) == "PENDING_PAYMENT"   # still leased to the dead worker
    shop.clock.now += LEASE
    shop.worker.run_once()
    assert shop.status(order_id) == "PAID"
