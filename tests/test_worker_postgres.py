# The payment worker against the real PostgreSQL database (DATABASE_URL
# from .env), with the fake provider from test_worker.py. These tests check
# the SQL: claiming with SKIP LOCKED, the lease, and that each result
# commits order, outbox and stock together. Like test_service.py, they
# ERASE whatever is in that database.
# Run from the project root: python -m pytest -q tests/test_worker_postgres.py
from datetime import datetime, timezone
import pytest
from sqlalchemy import text
from app.config import settings
from app.postgres_repository import PostgresRepository, make_engine
from app.service import OrderService
from app.worker import LEASE, Worker
from test_worker import Clock, FakeProvider
import seed

engine = make_engine(settings.database_url)
repo = PostgresRepository(engine)
HERO_SET = [{"itemId": "combo-hero-set", "qty": 1}]


@pytest.fixture
def service():
    seed.reset(engine)
    return OrderService(repo)


def place(service, key):
    return service.place_order("u-alice", key, HERO_SET).value["orderId"]


def row(sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).mappings().first()


def test_two_workers_never_claim_the_same_entry(service):
    for n in range(3):
        place(service, f"k{n}")
    now = datetime.now(timezone.utc)
    first = repo.unit_of_work().__enter__()
    second = repo.unit_of_work().__enter__()
    try:
        mine = first.claim_outbox(now, LEASE, 2)      # rows 1-2 stay locked...
        theirs = second.claim_outbox(now, LEASE, 5)   # ...so this skips them, no waiting
    finally:
        second.commit()
        first.commit()
    assert [e.id for e in mine] == [1, 2]
    assert [e.id for e in theirs] == [3]
    with repo.unit_of_work() as uow:                  # all three are leased now
        assert uow.claim_outbox(now, LEASE, 5) == []


def test_ended_order_gets_no_charge_on_postgres(service):
    provider = FakeProvider()
    cancelled = place(service, "k1")
    service.cancel_order("u-alice", cancelled)
    Worker(repo, provider).run_once()
    assert provider.charge_calls == 0
    assert row("SELECT status FROM outbox WHERE order_id = :id", id=cancelled)["status"] == \
        "SKIPPED"


def test_worker_results_commit_with_the_order_and_the_stock(service):
    provider = FakeProvider()
    worker = Worker(repo, provider)                   # the real clock

    provider.mode = "decline"
    declined = place(service, "k1")
    worker.run_once()
    provider.mode = "ok"
    paid = place(service, "k2")
    worker.run_once()

    assert row("SELECT status FROM orders WHERE id = :id", id=declined)["status"] == "FAILED"
    assert row("SELECT status, charge_id FROM orders WHERE id = :id", id=paid) == \
        {"status": "PAID", "charge_id": "ch_1"}
    assert row("SELECT remaining FROM batches WHERE id = 'b-burger-1'")["remaining"] == 9
    entries = row("SELECT COUNT(*) FILTER (WHERE status = 'FAILED') AS failed,"
                  " COUNT(*) FILTER (WHERE status = 'DONE') AS done,"
                  " COUNT(*) FILTER (WHERE processed_at IS NULL) AS open FROM outbox")
    assert entries == {"failed": 1, "done": 1, "open": 0}


def test_expiry_and_a_failed_refund_on_postgres(service):
    provider = FakeProvider()
    provider.mode = "timeout_all"                     # charged, but we never heard back
    late = place(service, "k1")
    worker = Worker(repo, provider, Clock(), rng=lambda: 0.5)   # a clock the test moves; no jitter
    worker.run_once()
    with engine.begin() as conn:                      # the payment window closes
        conn.execute(text("UPDATE orders SET payment_due_by = now() - interval '1 second'"
                          " WHERE id = :id"), {"id": late})
    worker.run_once()
    assert row("SELECT status FROM orders WHERE id = :id", id=late)["status"] == "EXPIRED"
    assert row("SELECT remaining FROM batches WHERE id = 'b-burger-1'")["remaining"] == 10

    provider.mode = "refund_fail"                     # the charge is found; refunds never work
    for _ in range(10):
        worker.clock.advance(seconds=10)
        worker.run_once()
    flagged = row("SELECT status, charge_id, needs_attention FROM orders WHERE id = :id", id=late)
    assert flagged == {"status": "EXPIRED", "charge_id": "ch_1", "needs_attention": True}
    with repo.unit_of_work() as uow:
        assert [(o.id, name) for o, name in uow.orders_needing_attention()] == [(late, "alice")]
