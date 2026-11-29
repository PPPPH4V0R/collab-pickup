# The waitlist on the real PostgreSQL database (DATABASE_URL from .env), under
# concurrency: a unit comes back (a cancel) at the same moment as someone
# else orders that item. The person waiting must get it; the buyer must get
# SOLD_OUT; stock never goes below 0. Like test_service.py, these tests
# ERASE whatever is in that database.
# Run from the project root: python -m pytest -q tests/test_waitlist_postgres.py
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from sqlalchemy import text
from app import domain
from app.config import settings
from app.postgres_repository import PostgresRepository, make_engine
from app.service import OrderService
import seed

engine = make_engine(settings.database_url)
BURGER = [{"itemId": "burger-hero", "qty": 1}]
ROUNDS = 5


@pytest.fixture
def service():
    seed.reset(engine)
    with engine.begin() as conn:                     # people who will wait, one per round
        for n in range(ROUNDS):
            conn.execute(text("INSERT INTO users (id, username, password_hash, role)"
                              " VALUES (:id, :u, 'x', 'customer')"),
                         {"id": f"u-w{n}", "u": f"waiter{n}"})
    return OrderService(PostgresRepository(engine))


def burgers_on_sale():
    with engine.connect() as conn:
        return conn.execute(text("SELECT remaining FROM batches WHERE id = 'b-burger-1'")).scalar()


def test_returned_unit_reaches_the_waitlist_not_a_racing_buyer(service):
    alice = [service.place_order("u-alice", f"a{n}", BURGER).value["orderId"]
             for n in range(10)]                     # all 10 burgers sold, one per order
    assert burgers_on_sale() == 0
    for n in range(ROUNDS):
        service.join_waitlist(f"u-w{n}", "burger-hero")
        start = Barrier(2)

        def cancel():
            start.wait()
            service.cancel_order("u-alice", alice[n])

        def buy():
            start.wait()
            return service.place_order("u-bob", f"b{n}", BURGER)

        with ThreadPoolExecutor(max_workers=2) as pool:
            cancelled, bought = pool.submit(cancel), pool.submit(buy)
            cancelled.result()
            assert bought.result().code == "SOLD_OUT"
        assert service.my_waitlist(f"u-w{n}")["entries"][0]["status"] == "OFFERED"
        assert burgers_on_sale() == 0


def test_two_units_back_at_once_with_one_person_waiting(service):
    alice = [service.place_order("u-alice", f"a{n}", BURGER).value["orderId"]
             for n in range(10)]
    service.join_waitlist("u-w0", "burger-hero")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda o: service.cancel_order("u-alice", o), alice[:2]))
    assert service.my_waitlist("u-w0")["entries"][0]["status"] == "OFFERED"
    assert burgers_on_sale() == 1                    # one held, one back on sale


def test_concurrent_joins_by_one_customer_make_one_open_entry(service):
    for n in range(10):
        service.place_order("u-alice", f"a{n}", BURGER)       # sold out
    def join(_):
        try:
            service.join_waitlist("u-w0", "burger-hero")
            return "joined"
        except domain.AlreadyOnWaitlist:
            return "already"
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(join, range(8)))
    assert sorted(results) == ["already"] * 7 + ["joined"]     # the unique index decides
    entry = service.my_waitlist("u-w0")["entries"][0]
    service.leave_waitlist("u-w0", int(entry["entryId"]))
    assert service.join_waitlist("u-w0", "burger-hero")["status"] == "WAITING"   # again
