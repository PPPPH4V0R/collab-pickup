# Upgrading a database that holds data from before gifts were things of
# their own (migrations 001-007) to 008 must keep the books: each combo's
# gift count becomes a gift with the same stock, every order keeps its gift
# or its place in line, and scheduled releases still come.
# The migrations run in a schema of their own inside one transaction that
# is rolled back at the end, so the database the app uses is not touched.
# Run from the project root: python -m pytest -q tests/test_migration_008.py
from pathlib import Path
from sqlalchemy import text
from app.config import settings
from app.postgres_repository import make_engine

engine = make_engine(settings.database_url)
MIGRATIONS = sorted((Path(__file__).parent.parent / "migrations").glob("*.sql"))

DATA_BEFORE_008 = """
INSERT INTO users (id, username, password_hash, role) VALUES
    ('u1', 'ann', 'x', 'customer'), ('u2', 'ben', 'x', 'customer'), ('u3', 'cy', 'x', 'customer');
INSERT INTO items (id, name, kind, price) VALUES
    ('burger', 'Burger', 'single', 14.00), ('set', 'Hero Set', 'combo', 19.00),
    ('duo', 'Duo', 'combo', 9.00);
INSERT INTO combo_components (combo_id, item_id, qty) VALUES ('set', 'burger', 1), ('duo', 'burger', 1);
INSERT INTO bonus_gifts (combo_id, remaining, clear_waitlist_on_restock) VALUES
    ('set', 0, false), ('duo', 4, true);
INSERT INTO orders (id, user_id, status, total, currency, payment_due_by, created_at, ready_estimate)
VALUES ('o1', 'u1', 'PAID', 19.00, 'CAD', now(), now(), now()),
       ('o2', 'u2', 'PENDING_PAYMENT', 19.00, 'CAD', now(), now(), now()),
       ('o3', 'u3', 'PENDING_PAYMENT', 28.00, 'CAD', now(), now(), now());
INSERT INTO order_bonuses (id, order_id, combo_id, included, waiting) VALUES
    (1, 'o1', 'set', true, false),
    (2, 'o2', 'set', false, true),
    (3, 'o3', 'duo', true, false),
    (4, 'o3', 'set', false, true);
INSERT INTO bonus_gift_releases (combo_id, release_at, quantity) VALUES
    ('set', now() + interval '1 day', 3);
"""


def test_upgrading_from_007_keeps_stock_lines_and_order_gifts():
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            conn.exec_driver_sql("CREATE SCHEMA upgrade_check")
            conn.exec_driver_sql("SET LOCAL search_path TO upgrade_check")
            for path in MIGRATIONS[:7]:
                conn.exec_driver_sql(path.read_text(encoding="utf-8"))
            conn.exec_driver_sql(DATA_BEFORE_008)
            assert MIGRATIONS[7].name == "008_gift_types.sql"
            conn.exec_driver_sql(MIGRATIONS[7].read_text(encoding="utf-8"))

            def rows(query):
                return [tuple(r) for r in conn.execute(text(query))]

            assert rows("SELECT id, name, remaining, clear_waitlist_on_restock FROM gifts"
                        " ORDER BY id") == [("gift-duo", "Duo gift", 4, True),
                                            ("gift-set", "Hero Set gift", 0, False)]
            assert rows("SELECT combo_id, gift_id, qty FROM combo_gifts ORDER BY combo_id") == \
                [("duo", "gift-duo", 1), ("set", "gift-set", 1)]
            # every order keeps its gift, or its place in that gift's line
            assert rows("SELECT id, order_id, combo_id, gift_id, included, waiting"
                        " FROM order_bonuses ORDER BY id") == [
                (1, "o1", "set", "gift-set", True, False),
                (2, "o2", "set", "gift-set", False, True),
                (3, "o3", "duo", "gift-duo", True, False),
                (4, "o3", "set", "gift-set", False, True)]
            assert rows("SELECT id FROM order_bonuses WHERE waiting AND gift_id = 'gift-set'"
                        " ORDER BY id") == [(2,), (4,)]
            assert rows("SELECT gift_id, quantity FROM bonus_gift_releases") == [("gift-set", 3)]
            assert rows("SELECT to_regclass('bonus_gifts') IS NULL") == [(True,)]
            # the new rows obey the same rules as before
            for bad in ("UPDATE gifts SET remaining = -1",
                        "UPDATE order_bonuses SET gift_id = NULL WHERE id = 1"):
                conn.exec_driver_sql("SAVEPOINT bad")
                try:
                    conn.exec_driver_sql(bad)
                    raise AssertionError(f"accepted: {bad}")
                except Exception as error:
                    if isinstance(error, AssertionError):
                        raise
                    conn.exec_driver_sql("ROLLBACK TO SAVEPOINT bad")
        finally:
            tx.rollback()
