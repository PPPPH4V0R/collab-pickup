# Tests for scheduled bonus gifts: staff schedule gifts for a combo, and the
# payment worker adds them to the combo's count when their time comes,
# exactly once. In memory first (with a test clock), then on PostgreSQL with
# orders taking gifts at the same moment.
# Run from the project root: python -m pytest -q tests/test_bonus_releases.py
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from sqlalchemy import text
from app.config import settings
from app.postgres_repository import PostgresRepository, make_engine
from app.service import OrderService
from app.worker import Worker
from test_worker import FakeProvider, Shop
import seed


def test_scheduled_gifts_show_on_the_menu_then_arrive_once():
    shop = Shop()
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    entry = shop.service.add_bonus_gifts("combo-hero-set", 2, tomorrow)
    assert (entry["bonusRemaining"], entry["nextBonusGifts"]) == (3, 2)
    assert datetime.fromisoformat(entry["nextRelease"]) == tomorrow.replace(microsecond=0)
    shop.worker.run_once()
    assert shop.stock()[1] == 3                              # not yet
    shop.clock.advance(days=1, seconds=1)
    shop.worker.run_once()
    shop.worker.run_once()                                   # a second round adds nothing
    assert shop.stock()[1] == 5
    combo = next(i for i in shop.service.get_menu()["items"] if i["id"] == "combo-hero-set")
    assert (combo["nextRelease"], combo["nextBonusGifts"]) == (None, None)


def test_gifts_for_a_past_time_are_added_at_once():
    shop = Shop()
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    entry = shop.service.add_bonus_gifts("combo-hero-set", 2, yesterday)
    assert (entry["bonusRemaining"], entry["nextRelease"]) == (5, None)


# ---------- on PostgreSQL ----------

engine = make_engine(settings.database_url)
HERO_SET = [{"itemId": "combo-hero-set", "qty": 1}]


def gifts_left():
    with engine.connect() as conn:
        return conn.execute(text("SELECT remaining FROM bonus_gifts"
                                 " WHERE combo_id = 'combo-hero-set'")).scalar()


def test_release_while_orders_take_gifts_loses_nothing_and_counts_once():
    seed.reset(engine)                                      # 3 gifts, 3 more due tomorrow
    with engine.begin() as conn:                            # and 5 due right now
        conn.execute(text("INSERT INTO bonus_gift_releases (combo_id, release_at, quantity)"
                          " VALUES ('combo-hero-set', now() - interval '1 second', 5)"))
    repo = PostgresRepository(engine)
    service = OrderService(repo)
    workers = [Worker(repo, FakeProvider()) for _ in range(3)]   # three workers race too

    def order(n):
        return service.place_order("u-alice", f"k{n}", HERO_SET)

    with ThreadPoolExecutor(max_workers=13) as pool:
        orders = [pool.submit(order, n) for n in range(10)]
        releases = [pool.submit(w.release_bonus_gifts) for w in workers]
        [f.result() for f in orders + releases]
    with engine.connect() as conn:
        given = conn.execute(text("SELECT COUNT(*) FROM order_bonuses WHERE included")).scalar()
        released = conn.execute(text("SELECT COUNT(*) FROM bonus_gift_releases"
                                     " WHERE released_at IS NOT NULL")).scalar()
    assert released == 1                                    # tomorrow's is still waiting
    assert gifts_left() == 3 + 5 - given                    # start + released - handed out
