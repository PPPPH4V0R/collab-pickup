# Gifts and their waitlists on the real PostgreSQL database (DATABASE_URL
# from .env), under concurrency. The Hero Set and the Snack Set share one
# gift, the Hero sticker. After every race the books must balance, per gift:
#     in stock + held by orders still going ahead = ever added
# Like test_service.py, these tests ERASE whatever is in that database.
# Run from the project root: python -m pytest -q tests/test_gift_waitlist_postgres.py
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import threading
import time
import pytest
from sqlalchemy import text
from app.config import settings
from app.postgres_repository import PostgresRepository, PostgresUnitOfWork, make_engine
from app.service import OrderService
from app.worker import Worker
from test_worker import FakeProvider
import seed

engine = make_engine(settings.database_url)
repo = PostgresRepository(engine)
SET = [{"itemId": "combo-hero-set", "qty": 1}]
WAIT = [{"itemId": "combo-hero-set", "qty": 1, "waitForGift": True}]
SNACK_WAIT = [{"itemId": "combo-snack-set", "qty": 1, "waitForGift": True}]
PEOPLE = 6


@pytest.fixture
def service():
    seed.reset(engine)                                   # 3 Hero stickers
    with engine.begin() as conn:
        for n in range(PEOPLE):
            conn.execute(text("INSERT INTO users (id, username, password_hash, role)"
                              " VALUES (:id, :u, 'x', 'customer')"),
                         {"id": f"u-w{n}", "u": f"waiter{n}"})
    service = OrderService(repo)
    service.gifted = [service.place_order("u-alice", f"a{n}", SET).value["orderId"]
                      for n in range(3)]                 # every gift taken
    return service


def sql(query, **params):
    with engine.connect() as conn:
        return conn.execute(text(query), params).scalar()


def gifts_left(gift="gift-hero-sticker"):
    return sql("SELECT remaining FROM gifts WHERE id = :g", g=gift)


def gifts_held(gift="gift-hero-sticker"):
    return sql("SELECT COUNT(*) FROM order_bonuses b JOIN orders o ON o.id = b.order_id"
               " WHERE b.included AND b.gift_id = :g"
               " AND o.status NOT IN ('CANCELLED', 'EXPIRED', 'FAILED', 'REFUNDED')", g=gift)


def bonus(service, user, order_id):
    return service.get_order(user, order_id)["bonus"][0]


def race(*jobs):
    """Run the jobs at the same moment (a barrier), and wait for all."""
    start = Barrier(len(jobs))

    def run(job):
        start.wait()
        return job()
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return [f.result() for f in [pool.submit(run, job) for job in jobs]]


def test_a_gift_comes_back_while_someone_orders_and_waits(service):
    for n in range(3):
        _, placed = race(lambda: service.cancel_order("u-alice", service.gifted[n]),
                         lambda: service.place_order(f"u-w{n}", f"w{n}", WAIT))
        # Whichever came first, the waiting customer ends up with the gift:
        # a cancel before the order leaves it in stock for the order; a cancel
        # after it hands it to the waiting unit.
        assert bonus(service, f"u-w{n}", placed.value["orderId"])["included"]
        assert gifts_left() == 0
        assert gifts_left() + gifts_held() == 3


def test_a_gift_given_to_an_order_cancelled_at_the_same_moment_is_not_lost(service):
    for n in range(3):
        waiting = service.place_order(f"u-w{n}", f"w{n}", WAIT).value["orderId"]
        race(lambda: service.cancel_order("u-alice", service.gifted[n]),
             lambda: service.cancel_order(f"u-w{n}", waiting))
        # Either the waiter left first (the gift went to stock) or got the
        # gift first and gave it back on cancelling: one gift in stock.
        assert gifts_left() == n + 1
        assert gifts_left() + gifts_held() == 3


def test_a_gift_comes_back_while_the_first_in_line_leaves(service):
    for n in range(3):
        order_id = service.place_order(f"u-w{n}", f"w{n}", WAIT).value["orderId"]
        entry = service.my_gift_waitlist(f"u-w{n}")["entries"][0]
        race(lambda: service.cancel_order("u-alice", service.gifted[n]),
             lambda: service.leave_gift_waitlist(f"u-w{n}", int(entry["entryId"])))
        got_it = bonus(service, f"u-w{n}", order_id)["included"]
        assert gifts_left() == (0 if got_it else 1)
        assert gifts_left() + gifts_held() == 3
        if not got_it:
            service.place_order("u-bob", f"b{n}", SET)  # take it, so the next round starts at 0


def test_restocks_serve_the_line_or_clear_it_now_or_when_scheduled(service):
    first, second = [service.place_order(f"u-w{n}", f"w{n}", WAIT).value["orderId"]
                     for n in range(2)]
    service.add_bonus_gifts("combo-hero-set", 3)          # keeps its line: line first
    assert bonus(service, "u-w0", first)["included"] and bonus(service, "u-w1", second)["included"]
    assert gifts_left() == 1

    service.add_menu_item("duo", "Duo", "combo", "9.00", None, None,
                          [{"itemId": "drink-blue-soda", "qty": 1}], 0,
                          clear_waitlist_on_restock=True)
    duo = [{"itemId": "duo", "qty": 1, "waitForGift": True}]
    waiter = service.place_order("u-w2", "d1", duo).value["orderId"]
    with engine.begin() as conn:                          # a release that is due now
        conn.execute(text("INSERT INTO bonus_gift_releases (gift_id, release_at, quantity)"
                          " VALUES ('gift-duo', now() - interval '1 second', 2)"))
    Worker(repo, FakeProvider()).release_bonus_gifts()    # clears its line, all to stock
    assert service.get_order("u-w2", waiter)["bonus"][0]["waiting"] is False
    assert (gifts_left("gift-duo"), gifts_held("gift-duo")) == (2, 0)


def test_places_in_line_move_up(service):
    orders = [service.place_order(f"u-w{n}", f"w{n}", WAIT).value for n in range(3)]
    assert [o["bonus"][0]["ahead"] for o in orders] == [0, 1, 2]
    first = service.my_gift_waitlist("u-w0")["entries"][0]
    service.leave_gift_waitlist("u-w0", int(first["entryId"]))
    assert [bonus(service, f"u-w{n}", orders[n]["orderId"])["ahead"] for n in (1, 2)] == [0, 1]
    service.cancel_order("u-alice", service.gifted[0])    # w1 gets the gift
    assert bonus(service, "u-w2", orders[2]["orderId"])["ahead"] == 0


def test_many_cancels_and_waiting_orders_at_once_keep_the_books(service):
    jobs = [lambda n=n: service.cancel_order("u-alice", service.gifted[n]) for n in range(3)]
    jobs += [lambda n=n: service.place_order(f"u-w{n}", f"w{n}", WAIT) for n in range(PEOPLE)]
    race(*jobs)
    assert gifts_left() + gifts_held() == 3
    assert gifts_left() == 0                               # 6 waited for 3 returned gifts
    assert sql("SELECT COUNT(*) FROM order_bonuses WHERE waiting") == PEOPLE - 3


def test_a_gift_handed_to_an_order_while_it_is_being_cancelled_comes_back(service, monkeypatch):
    # Make the race happen on purpose: the waiter's cancel has read its order
    # (no gift yet) and pauses before locking; meanwhile alice's cancel hands
    # the returned gift to that waiting unit. return_stock() must read the
    # waiter's rows again under the lock, or that gift would vanish.
    paused = threading.local()
    lock_batches = PostgresUnitOfWork.lock_batches

    def slow_lock_batches(uow, ids):
        if getattr(paused, "on", False):
            time.sleep(0.5)
        return lock_batches(uow, ids)
    monkeypatch.setattr(PostgresUnitOfWork, "lock_batches", slow_lock_batches)

    waiter = service.place_order("u-w0", "w0", WAIT).value["orderId"]

    def waiter_cancels():
        paused.on = True
        service.cancel_order("u-w0", waiter)
    thread = threading.Thread(target=waiter_cancels)
    thread.start()
    time.sleep(0.2)                                       # the waiter has read its order
    service.cancel_order("u-alice", service.gifted[0])    # hands the gift to the waiter
    thread.join()
    assert gifts_left() == 1                              # it came back to stock
    assert gifts_left() + gifts_held() == 3


def test_two_combos_with_the_same_gift_race_for_its_last_ones():
    seed.reset(engine)                                   # 3 stickers, 10 burgers
    service = OrderService(repo)
    hero = [{"itemId": "combo-hero-set", "qty": 1}]
    snack = [{"itemId": "combo-snack-set", "qty": 1}]
    jobs = [lambda n=n: service.place_order("u-alice", f"k{n}", hero if n % 2 else snack)
            for n in range(8)]
    race(*jobs)
    assert sql("SELECT COUNT(*) FROM order_bonuses WHERE included") == 3
    assert gifts_left() == 0
    assert sql("SELECT COUNT(*) FROM order_bonuses WHERE NOT included") == 5


def test_a_shared_line_is_served_in_order_whichever_combo_gave_the_gift_back(service):
    snack = service.place_order("u-w0", "w0", SNACK_WAIT).value["orderId"]
    hero = service.place_order("u-w1", "w1", WAIT).value["orderId"]
    assert bonus(service, "u-w1", hero)["ahead"] == 1
    service.cancel_order("u-alice", service.gifted[0])    # a Hero Set gives its sticker back
    assert bonus(service, "u-w0", snack)["included"]       # the Snack Set was first in line
    assert bonus(service, "u-w1", hero)["ahead"] == 0
    assert gifts_left() + gifts_held() == 3


def test_both_combos_cancel_and_wait_at_once_and_the_gift_keeps_its_books(service):
    jobs = [lambda n=n: service.cancel_order("u-alice", service.gifted[n]) for n in range(3)]
    jobs += [lambda n=n: service.place_order(f"u-w{n}", f"w{n}", WAIT if n % 2 else SNACK_WAIT)
             for n in range(PEOPLE)]
    race(*jobs)
    assert gifts_left() + gifts_held() == 3
    assert gifts_left() == 0
    assert sql("SELECT COUNT(*) FROM order_bonuses WHERE waiting") == PEOPLE - 3


def test_an_order_with_both_combos_and_a_restock_at_the_same_moment(service):
    both = [{"itemId": "combo-hero-set", "qty": 1, "waitForGift": True},
            {"itemId": "combo-snack-set", "qty": 1, "waitForGift": True}]
    jobs = [lambda n=n: service.place_order(f"u-w{n}", f"w{n}", both) for n in range(3)]
    jobs += [lambda: service.add_gift_stock("gift-hero-sticker", 2),
             lambda: service.cancel_order("u-alice", service.gifted[0])]
    race(*jobs)                                          # no deadlock, nothing lost
    assert gifts_left() + gifts_held() == 3 + 2
    assert sql("SELECT COUNT(*) FROM order_bonuses WHERE waiting") == 6 - 3
