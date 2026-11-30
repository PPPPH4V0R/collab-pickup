# Resets the database to the demo data. Every demo script calls reset()
# first, so each run starts from the same state.
# Run: python seed.py
#      python seed.py --if-empty   (only when there are no users yet; used by
#                                   the container, so a restart keeps the data;
#                                   otherwise it only resets the demo users'
#                                   password to DEMO_PASSWORD)
import os
import sys
from sqlalchemy import create_engine, text
from app.auth import hash_password
from app.config import settings

# The demo users all get this password. It is demo data, not a secret:
# real secrets (the database password, the JWT key) stay in .env.
# A deployment that anyone can reach sets its own DEMO_PASSWORD instead.
DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD", "collab123")

USERS = [("u-alice", "alice", "customer"),
         ("u-bob", "bob", "customer"),
         ("u-staff", "staff", "staff")]

# id, name, kind, price, limited, per_order_limit, category
ITEMS = [("burger-hero", "Hero Burger", "single", "14.00", True, 2, "food"),
         ("drink-blue-soda", "Blue Soda", "single", "5.50", True, None, "drink"),
         ("drink-lemonade", "Lemonade", "single", "6.00", True, None, "drink"),
         ("fries", "Fries", "single", "4.50", False, None, "food"),
         ("combo-hero-set", "Hero Set (burger + drink)", "combo", "19.00", False, None, "other"),
         ("combo-snack-set", "Snack Set (burger + fries)", "combo", "16.50", False, None, "other")]

# combo, item, qty, slot (None = fixed). The item in a slot is its default.
COMBO_COMPONENTS = [("combo-hero-set", "burger-hero", 1, None),
                    ("combo-hero-set", "drink-blue-soda", 1, "drink"),
                    ("combo-snack-set", "burger-hero", 1, None),
                    ("combo-snack-set", "fries", 1, None)]
COMBO_OPTIONS = [("combo-hero-set", "drink", "drink-lemonade")]   # or a Lemonade instead

# Release times are relative to "now" so the demo looks the same at any
# time of day: one burger batch is already on sale, the second is not.
BATCHES = [("b-burger-1", "burger-hero", "-1 hour", 10),
           ("b-burger-2", "burger-hero", "+1 day", 6),
           ("b-soda-1", "drink-blue-soda", "-1 hour", 10),
           ("b-lemonade-1", "drink-lemonade", "-1 hour", 10)]

# id, name, in stock, clear its waitlist on restock? (False: restocked
# stock goes to the waiting orders first)
GIFTS = [("gift-hero-sticker", "Hero sticker", 3, False)]
# Both combos come with one Hero sticker: they share its stock and its line.
COMBO_GIFTS = [("combo-hero-set", "gift-hero-sticker", 1),
               ("combo-snack-set", "gift-hero-sticker", 1)]
GIFT_RELEASES = [("gift-hero-sticker", "+1 day", 3)]   # 3 more stickers tomorrow


def reset(engine):
    with engine.begin() as conn:
        conn.execute(text(
            "TRUNCATE users, items, combo_components, batches, gifts, combo_gifts,"
            " orders, order_lines, order_claims, order_bonuses,"
            " idempotency_records, outbox, bonus_gift_releases,"
            " combo_options, order_rules"
            " RESTART IDENTITY CASCADE"))
        password_hash = hash_password(DEMO_PASSWORD)
        for user_id, username, role in USERS:
            conn.execute(text("INSERT INTO users (id, username, password_hash, role)"
                              " VALUES (:id, :u, :h, :r)"),
                         {"id": user_id, "u": username, "h": password_hash, "r": role})
        for item_id, name, kind, price, limited, limit, category in ITEMS:
            conn.execute(text("INSERT INTO items (id, name, kind, price, limited,"
                              " per_order_limit, category)"
                              " VALUES (:id, :n, :k, :p, :l, :lim, :cat)"),
                         {"id": item_id, "n": name, "k": kind, "p": price,
                          "l": limited, "lim": limit, "cat": category})
        for combo_id, item_id, qty, slot in COMBO_COMPONENTS:
            conn.execute(text("INSERT INTO combo_components (combo_id, item_id, qty, slot)"
                              " VALUES (:c, :i, :q, :s)"),
                         {"c": combo_id, "i": item_id, "q": qty, "s": slot})
        for combo_id, slot, item_id in COMBO_OPTIONS:
            conn.execute(text("INSERT INTO combo_options (combo_id, slot, item_id)"
                              " VALUES (:c, :s, :i)"),
                         {"c": combo_id, "s": slot, "i": item_id})
        for batch_id, item_id, offset, quantity in BATCHES:
            conn.execute(text("INSERT INTO batches (id, item_id, release_at, quantity, remaining)"
                              " VALUES (:id, :i, now() + CAST(:off AS interval), :q, :q)"),
                         {"id": batch_id, "i": item_id, "off": offset, "q": quantity})
        for gift_id, name, remaining, clear in GIFTS:
            conn.execute(text("INSERT INTO gifts (id, name, remaining, clear_waitlist_on_restock)"
                              " VALUES (:id, :n, :r, :clear)"),
                         {"id": gift_id, "n": name, "r": remaining, "clear": clear})
        for combo_id, gift_id, qty in COMBO_GIFTS:
            conn.execute(text("INSERT INTO combo_gifts (combo_id, gift_id, qty)"
                              " VALUES (:c, :g, :q)"), {"c": combo_id, "g": gift_id, "q": qty})
        for gift_id, offset, quantity in GIFT_RELEASES:
            conn.execute(text("INSERT INTO bonus_gift_releases (gift_id, release_at, quantity)"
                              " VALUES (:g, now() + CAST(:off AS interval), :q)"),
                         {"g": gift_id, "off": offset, "q": quantity})


def has_users(engine):
    with engine.connect() as conn:
        return conn.execute(text("SELECT EXISTS (SELECT 1 FROM users)")).scalar()


def set_demo_passwords(engine):
    # Keeps the demo users' password equal to DEMO_PASSWORD, so changing it
    # on a running deployment takes effect at the next start.
    with engine.begin() as conn:
        for user_id, _, _ in USERS:
            conn.execute(text("UPDATE users SET password_hash = :h WHERE id = :id"),
                         {"h": hash_password(DEMO_PASSWORD), "id": user_id})


if __name__ == "__main__":
    engine = create_engine(settings.database_url)
    if "--if-empty" in sys.argv and has_users(engine):
        set_demo_passwords(engine)
        print("Demo data: the database already has data, left as it is "
              "(demo users' password set from DEMO_PASSWORD).")
        sys.exit(0)
    reset(engine)
    print("Demo data loaded: users alice, bob (customers) and staff; Lemonade; "
          "Hero Burger, Blue Soda, Fries, Hero Set and Snack Set sharing 3 Hero stickers.")
