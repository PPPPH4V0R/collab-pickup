# The PostgreSQL implementation of the repository interface: all SQL lives
# here. It turns rows into domain objects and back. A unit of work is one
# database transaction, held on one pooled connection.
import json
from sqlalchemy import create_engine, text
from app.domain import (Item, Batch, Gift, BonusRelease, Order, OrderLine, Claim, Bonus,
                        OrderRule, OutboxEntry)
from app.repository import DuplicateGift, DuplicateRequest, Repository, UnitOfWork


def make_engine(url):
    # READ COMMITTED is PostgreSQL's default; we set it explicitly because
    # the locking design depends on it: after waiting for a FOR UPDATE lock,
    # a statement sees the row as the previous holder committed it.
    # The pool is large enough for the 100-thread race demo to make progress.
    return create_engine(url, isolation_level="READ COMMITTED",
                         pool_size=10, max_overflow=20)


class PostgresRepository(Repository):
    def __init__(self, engine):
        self.engine = engine

    def unit_of_work(self):
        return PostgresUnitOfWork(self.engine)


class PostgresUnitOfWork(UnitOfWork):
    def __init__(self, engine):
        self.engine = engine

    def __enter__(self):
        self.conn = self.engine.connect()
        self.conn.begin()
        return self

    def commit(self):
        self.conn.commit()
        self.conn.close()

    def rollback(self):
        self.conn.rollback()
        self.conn.close()

    def _run(self, sql, params=None):
        return self.conn.execute(text(sql), params or {})

    # ---------- health ----------

    def ping(self):
        self._run("SELECT 1")

    # ---------- users ----------

    def find_user(self, username):
        return self._run("SELECT id, username, password_hash, role FROM users"
                         " WHERE username = :u", {"u": username}).mappings().first()

    def username_of(self, user_id):
        return self._run("SELECT username FROM users WHERE id = :id",
                         {"id": user_id}).scalar()

    def add_user(self, user):
        # Same idea as the idempotency record: the UNIQUE constraint on
        # username decides. If a concurrent sign-up inserted the same name,
        # this INSERT waits for it to end, then skips (0 rows) -- no 500.
        inserted = self._run("INSERT INTO users (id, username, password_hash, role)"
                             " VALUES (:id, :username, :password_hash, :role)"
                             " ON CONFLICT (username) DO NOTHING", user).rowcount
        return inserted == 1

    # ---------- menu ----------

    def load_items(self):
        """Every menu entry, hidden ones too, with each combo's components.
        Returns {id: Item}."""
        items = {}
        for r in self._run(f"SELECT {ITEM_COLUMNS} FROM items ORDER BY kind DESC, id").mappings():
            items[r["id"]] = _item(r)
        for r in self._run("SELECT combo_id, item_id, qty, slot FROM combo_components"
                           " ORDER BY combo_id, item_id").mappings():
            combo = items[r["combo_id"]]
            combo.components[r["item_id"]] = r["qty"]
            if r["slot"]:
                combo.choices[r["slot"]] = [r["item_id"]]          # the default comes first
        for r in self._run("SELECT combo_id, slot, item_id FROM combo_options"
                           " ORDER BY combo_id, slot, item_id").mappings():
            items[r["combo_id"]].choices[r["slot"]].append(r["item_id"])
        for r in self._run("SELECT combo_id, gift_id, qty FROM combo_gifts").mappings():
            items[r["combo_id"]].gifts[r["gift_id"]] = r["qty"]
        return items

    def lock_item(self, item_id):
        row = self._run(f"SELECT {ITEM_COLUMNS} FROM items WHERE id = :id FOR UPDATE",
                        {"id": item_id}).mappings().first()
        return _item(row) if row else None

    def set_item_hidden(self, item_id, hidden):
        self._run("UPDATE items SET hidden = :h WHERE id = :id", {"h": hidden, "id": item_id})

    def item_names(self):
        return dict(self._run("SELECT id, name FROM items").all())

    def load_released_batches(self, item_ids, lock):
        """Batches of these items that are already on sale, earliest first.
        With lock=True the rows are locked with FOR UPDATE until commit, in
        the fixed order item_id -> release_at -> id. Every transaction locks
        batch rows in this same order, so two orders can never wait on each
        other in a circle (no deadlock)."""
        sql = ("SELECT id, item_id, release_at, quantity, remaining FROM batches"
               " WHERE item_id = ANY(:ids) AND release_at <= now()"
               " ORDER BY item_id, release_at, id")
        if lock:
            sql += " FOR UPDATE"
        return [Batch(**r) for r in self._run(sql, {"ids": list(item_ids)}).mappings()]

    def load_upcoming_batches(self, item_ids):
        rows = self._run("SELECT id, item_id, release_at, quantity, remaining FROM batches"
                         " WHERE item_id = ANY(:ids) AND release_at > now()"
                         " ORDER BY item_id, release_at, id",
                         {"ids": list(item_ids)}).mappings()
        return [Batch(**r) for r in rows]

    def lock_batches(self, batch_ids):
        """Lock specific batches (used by cancel), in the same order as above.
        Returns {batch_id: Batch}."""
        rows = self._run("SELECT id, item_id, release_at, quantity, remaining FROM batches"
                         " WHERE id = ANY(:ids)"
                         " ORDER BY item_id, release_at, id FOR UPDATE",
                         {"ids": list(batch_ids)}).mappings()
        return {r["id"]: Batch(**r) for r in rows}

    GIFT_COLUMNS = "id, name, remaining, clear_waitlist_on_restock"

    def load_gifts(self, gift_ids, lock):
        """Gifts, locked with FOR UPDATE in gift_id order when lock=True.
        Gift rows are always locked after batch rows (the same order in
        every transaction, so none waits on another in a circle)."""
        sql = (f"SELECT {self.GIFT_COLUMNS} FROM gifts"
               " WHERE id = ANY(:ids) ORDER BY id")
        if lock:
            sql += " FOR UPDATE"
        rows = self._run(sql, {"ids": list(gift_ids)}).mappings()
        return {r["id"]: Gift(**r) for r in rows}

    def list_gifts(self):
        return [Gift(**r) for r in self._run(f"SELECT {self.GIFT_COLUMNS} FROM gifts"
                                             " ORDER BY id").mappings()]

    def add_gift(self, gift):
        # The primary key decides between two staff adding the same id at once.
        return self._run("INSERT INTO gifts (id, name, remaining, clear_waitlist_on_restock)"
                         " VALUES (:id, :n, :r, :c) ON CONFLICT (id) DO NOTHING",
                         {"id": gift.id, "n": gift.name, "r": gift.remaining,
                          "c": gift.clear_waitlist_on_restock}).rowcount == 1

    def save_stock(self, batches, gifts):
        for b in batches:
            self._run("UPDATE batches SET remaining = :r WHERE id = :id",
                      {"r": b.remaining, "id": b.id})
        for g in gifts:
            self._run("UPDATE gifts SET remaining = :r WHERE id = :id",
                      {"r": g.remaining, "id": g.id})

    def add_batch(self, batch):
        self._run("INSERT INTO batches (id, item_id, release_at, quantity, remaining)"
                  " VALUES (:id, :item_id, :release_at, :quantity, :remaining)",
                  {"id": batch.id, "item_id": batch.item_id, "release_at": batch.release_at,
                   "quantity": batch.quantity, "remaining": batch.remaining})

    def add_item(self, item, own_gift):
        # The primary key decides between two staff adding the same id at
        # once, like the username on sign-up: 0 rows = taken, never a 500.
        inserted = self._run(
            "INSERT INTO items (id, name, kind, price, limited, per_order_limit, category)"
            " VALUES (:id, :name, :kind, :price, :limited, :limit, :category)"
            " ON CONFLICT (id) DO NOTHING",
            {"id": item.id, "name": item.name, "kind": item.kind, "price": item.price,
             "limited": item.limited, "limit": item.per_order_limit,
             "category": item.category}).rowcount
        if inserted == 0:
            return False
        slot_of = {allowed[0]: slot for slot, allowed in item.choices.items()}
        for part_id, qty in item.components.items():
            self._run("INSERT INTO combo_components (combo_id, item_id, qty, slot)"
                      " VALUES (:c, :i, :q, :s)",
                      {"c": item.id, "i": part_id, "q": qty, "s": slot_of.get(part_id)})
        for slot, allowed in item.choices.items():
            for option in allowed[1:]:                 # the default is the component row
                self._run("INSERT INTO combo_options (combo_id, slot, item_id)"
                          " VALUES (:c, :s, :i)", {"c": item.id, "s": slot, "i": option})
        if own_gift is not None and not self.add_gift(own_gift):
            raise DuplicateGift()                     # rolls the item back too
        for gift_id, qty in item.gifts.items():
            self._run("INSERT INTO combo_gifts (combo_id, gift_id, qty) VALUES (:c, :g, :q)",
                      {"c": item.id, "g": gift_id, "q": qty})
        return True

    def add_bonus_release(self, release):
        release.id = self._run(
            "INSERT INTO bonus_gift_releases (gift_id, release_at, quantity)"
            " VALUES (:g, :at, :q) RETURNING id",
            {"g": release.gift_id, "at": release.release_at, "q": release.quantity}).scalar()

    def pending_bonus_releases(self, gift_ids):
        rows = self._run("SELECT id, gift_id, release_at, quantity, released_at"
                         " FROM bonus_gift_releases"
                         " WHERE gift_id = ANY(:ids) AND released_at IS NULL"
                         " ORDER BY release_at, id", {"ids": list(gift_ids)}).mappings()
        return [BonusRelease(**r) for r in rows]

    def due_bonus_release_ids(self, now):
        return list(self._run("SELECT id FROM bonus_gift_releases"
                              " WHERE released_at IS NULL AND release_at <= :now ORDER BY id",
                              {"now": now}).scalars())

    def mark_bonus_release_done(self, release_id, now):
        # Marking it first locks the row: a second worker's UPDATE waits,
        # then finds released_at set and changes 0 rows, so a release is
        # made once.
        row = self._run("UPDATE bonus_gift_releases SET released_at = :now"
                        " WHERE id = :id AND released_at IS NULL"
                        " RETURNING id, gift_id, release_at, quantity, released_at",
                        {"now": now, "id": release_id}).mappings().first()
        return BonusRelease(**row) if row else None

    def load_order_rules(self):
        rows = self._run("SELECT id, category, min_qty, active FROM order_rules"
                         " WHERE active ORDER BY id").mappings()
        return [OrderRule(**r) for r in rows]

    def add_order_rule(self, rule):
        rule.id = self._run("INSERT INTO order_rules (category, min_qty) VALUES (:c, :m)"
                            " RETURNING id", {"c": rule.category, "m": rule.min_qty}).scalar()

    def deactivate_order_rule(self, rule_id):
        row = self._run("UPDATE order_rules SET active = false WHERE id = :id AND active"
                        " RETURNING id, category, min_qty, active", {"id": rule_id}).mappings().first()
        return OrderRule(**row) if row else None

    # ---------- orders ----------

    def add_order(self, order):
        self._run("INSERT INTO orders (id, user_id, status, total, currency,"
                  " payment_due_by, created_at, ready_estimate)"
                  " VALUES (:id, :u, :s, :t, :c, :due, :at, :ready)",
                  {"id": order.id, "u": order.user_id, "s": order.status,
                   "t": order.total, "c": order.currency,
                   "due": order.payment_due_by, "at": order.created_at,
                   "ready": order.ready_estimate})
        for line in order.lines:
            self._run("INSERT INTO order_lines (order_id, item_id, qty, unit_price, choices)"
                      " VALUES (:o, :i, :q, :p, CAST(:ch AS jsonb))",
                      {"o": order.id, "i": line.item_id, "q": line.qty, "p": line.unit_price,
                       "ch": json.dumps(line.choices) if line.choices else None})
        for claim in order.claims:
            self._run("INSERT INTO order_claims (order_id, batch_id, item_id, qty)"
                      " VALUES (:o, :b, :i, :q)",
                      {"o": order.id, "b": claim.batch_id, "i": claim.item_id, "q": claim.qty})
        for bonus in order.bonuses:
            bonus.order_id = order.id
            bonus.id = self._run("INSERT INTO order_bonuses (order_id, combo_id, gift_id,"
                                 " included, waiting) VALUES (:o, :c, :g, :inc, :w) RETURNING id",
                                 {"o": order.id, "c": bonus.combo_id, "g": bonus.gift_id,
                                  "inc": bonus.included, "w": bonus.waiting}).scalar()

    def get_order(self, order_id, user_id, lock=False):
        """An order is always looked up by its id AND its owner, so one
        customer can never load another customer's order."""
        sql = ("SELECT * FROM orders WHERE id = :id AND user_id = :u")
        if lock:
            sql += " FOR UPDATE"
        row = self._run(sql, {"id": order_id, "u": user_id}).mappings().first()
        return self._to_order(row) if row else None

    def list_orders(self, user_id):
        rows = self._run("SELECT * FROM orders WHERE user_id = :u ORDER BY created_at DESC",
                         {"u": user_id}).mappings().all()
        return [self._to_order(r) for r in rows]

    def save_order(self, order):
        """Write back what can change after an order is placed."""
        self._run("UPDATE orders SET status = :s, charge_id = :c, needs_attention = :n"
                  " WHERE id = :id",
                  {"s": order.status, "c": order.charge_id, "n": order.needs_attention,
                   "id": order.id})

    def _to_order(self, row):
        p = {"o": row["id"]}
        lines = [OrderLine(r["item_id"], r["qty"], r["unit_price"], r["choices"]) for r in self._run(
            "SELECT item_id, qty, unit_price, choices FROM order_lines WHERE order_id = :o"
            " ORDER BY id",
            p).mappings()]
        claims = [Claim(r["batch_id"], r["item_id"], r["qty"]) for r in self._run(
            "SELECT batch_id, item_id, qty FROM order_claims WHERE order_id = :o ORDER BY id",
            p).mappings()]
        bonuses = [Bonus(**r) for r in self._run(
            f"SELECT {self.BONUS_COLUMNS} FROM order_bonuses WHERE order_id = :o ORDER BY id",
            p).mappings()]
        return Order(row["id"], row["user_id"], row["status"], row["total"], row["currency"],
                     row["payment_due_by"], row["created_at"], lines, claims, bonuses,
                     row["charge_id"], row["needs_attention"], row["ready_estimate"])

    # ---------- outbox: payment calls we owe ----------

    def add_outbox(self, entry):
        self._run("INSERT INTO outbox (order_id, kind, payload, correlation_id)"
                  " VALUES (:o, :k, CAST(:p AS jsonb), :c)",
                  {"o": entry.order_id, "k": entry.kind, "p": json.dumps(entry.payload),
                   "c": entry.correlation_id})

    def claim_outbox(self, now, lease, limit):
        # FOR UPDATE SKIP LOCKED: if another worker is claiming some of these
        # rows right now, we skip them instead of waiting, so two workers
        # never take the same entry. Moving next_attempt_at forward (the
        # lease) keeps them apart after this transaction commits.
        rows = self._run(
            "UPDATE outbox SET next_attempt_at = :until"
            " WHERE id IN (SELECT id FROM outbox"
            "              WHERE status = 'PENDING' AND next_attempt_at <= :now"
            "              ORDER BY id LIMIT :n FOR UPDATE SKIP LOCKED)"
            " RETURNING id, order_id, kind, payload, correlation_id, status, attempts,"
            "           next_attempt_at, last_error",
            {"now": now, "until": now + lease, "n": limit}).mappings().all()
        return sorted((OutboxEntry(**r) for r in rows), key=lambda e: e.id)

    def save_outbox(self, entry):
        self._run("UPDATE outbox SET status = :s, attempts = :a, next_attempt_at = :t,"
                  " last_error = :e,"
                  " processed_at = CASE WHEN :s = 'PENDING' THEN NULL ELSE now() END"
                  " WHERE id = :id",
                  {"s": entry.status, "a": entry.attempts, "t": entry.next_attempt_at,
                   "e": entry.last_error, "id": entry.id})

    # ---------- for the payment worker and staff ----------

    def find_order(self, order_id):
        row = self._run("SELECT * FROM orders WHERE id = :id",
                        {"id": order_id}).mappings().first()
        return self._to_order(row) if row else None

    def lock_order(self, order_id):
        row = self._run("SELECT * FROM orders WHERE id = :id FOR UPDATE",
                        {"id": order_id}).mappings().first()
        return self._to_order(row) if row else None

    def overdue_order_ids(self, now):
        return list(self._run("SELECT id FROM orders WHERE status = 'PENDING_PAYMENT'"
                              " AND payment_due_by <= :now ORDER BY id",
                              {"now": now}).scalars())

    def orders_in_progress(self):
        rows = self._run("SELECT o.*, u.username FROM orders o JOIN users u ON u.id = o.user_id"
                         " WHERE o.status IN ('PAID', 'PREPARING', 'READY')"
                         " ORDER BY o.created_at").mappings().all()
        return [(self._to_order(r), r["username"]) for r in rows]

    def orders_needing_attention(self):
        rows = self._run("SELECT o.*, u.username FROM orders o JOIN users u ON u.id = o.user_id"
                         " WHERE o.needs_attention ORDER BY o.created_at").mappings().all()
        return [(self._to_order(r), r["username"]) for r in rows]

    # ---------- the gift waitlist: Bonus rows that wait for a gift ----------

    BONUS_COLUMNS = "id, order_id, combo_id, gift_id, included, waiting"

    def lock_waiting_bonuses(self, gift_ids):
        rows = self._run(f"SELECT {self.BONUS_COLUMNS} FROM order_bonuses"
                         " WHERE waiting AND gift_id = ANY(:ids) ORDER BY id FOR UPDATE",
                         {"ids": list(gift_ids)}).mappings()
        return [Bonus(**r) for r in rows]

    def lock_order_bonuses(self, order_id):
        rows = self._run(f"SELECT {self.BONUS_COLUMNS} FROM order_bonuses"
                         " WHERE order_id = :o ORDER BY id FOR UPDATE", {"o": order_id}).mappings()
        return [Bonus(**r) for r in rows]

    def save_bonuses(self, bonuses):
        for b in bonuses:
            self._run("UPDATE order_bonuses SET included = :inc, waiting = :w WHERE id = :id",
                      {"inc": b.included, "w": b.waiting, "id": b.id})

    def waiting_ahead(self, bonus_ids):
        # Read only: a place in line is information, not something to lock.
        rows = self._run("SELECT b.id, (SELECT COUNT(*) FROM order_bonuses w"
                         "               WHERE w.waiting AND w.gift_id = b.gift_id"
                         "               AND w.id < b.id) AS ahead"
                         " FROM order_bonuses b WHERE b.id = ANY(:ids)",
                         {"ids": list(bonus_ids)}).mappings()
        return {r["id"]: r["ahead"] for r in rows}

    def waitlist_lengths(self, gift_ids):
        rows = self._run("SELECT gift_id, COUNT(*) AS n FROM order_bonuses"
                         " WHERE waiting AND gift_id = ANY(:ids) GROUP BY gift_id",
                         {"ids": list(gift_ids)}).mappings()
        return {r["gift_id"]: r["n"] for r in rows}

    def list_waiting(self, user_id):
        rows = self._run("SELECT b.id, b.order_id, b.combo_id, b.gift_id, b.included, b.waiting,"
                         " o.created_at FROM order_bonuses b JOIN orders o ON o.id = b.order_id"
                         " WHERE b.waiting AND o.user_id = :u ORDER BY b.id",
                         {"u": user_id}).mappings().all()
        return [(_bonus(r), r["created_at"]) for r in rows]

    def find_bonus(self, bonus_id, user_id, lock=False):
        sql = ("SELECT b.id, b.order_id, b.combo_id, b.gift_id, b.included, b.waiting,"
               " o.created_at"
               " FROM order_bonuses b JOIN orders o ON o.id = b.order_id"
               " WHERE b.id = :id AND o.user_id = :u")       # only your own
        if lock:
            sql += " FOR UPDATE OF b"
        r = self._run(sql, {"id": bonus_id, "u": user_id}).mappings().first()
        if r is None:
            return None
        return _bonus(r), r["created_at"]

    # ---------- idempotency records ----------

    def find_outcome(self, user_id, key):
        """Returns (request_hash, stored outcome) or None."""
        row = self._run("SELECT request_hash, ok, code, value_json FROM idempotency_records"
                        " WHERE user_id = :u AND key = :k",
                        {"u": user_id, "k": key}).mappings().first()
        if row is None:
            return None
        return row["request_hash"], {"ok": row["ok"], "code": row["code"],
                                     "value": row["value_json"]}

    def record_outcome(self, user_id, key, request_hash, outcome):
        """Store the outcome in THIS transaction, next to the order it
        describes. The primary key (user_id, key) decides who wins: if a
        concurrent request already inserted the same key, PostgreSQL makes
        this INSERT wait until that transaction ends, then skips it (0 rows)."""
        inserted = self._run(
            "INSERT INTO idempotency_records (user_id, key, request_hash, ok, code, value_json)"
            " VALUES (:u, :k, :h, :ok, :code, CAST(:v AS jsonb))"
            " ON CONFLICT (user_id, key) DO NOTHING",
            {"u": user_id, "k": key, "h": request_hash, "ok": outcome["ok"],
             "code": outcome["code"], "v": json.dumps(outcome["value"])}).rowcount
        if inserted == 0:
            raise DuplicateRequest()


ITEM_COLUMNS = "id, name, kind, price, limited, per_order_limit, category, hidden"


def _item(row):
    return Item(row["id"], row["name"], row["kind"], row["price"], row["limited"],
                row["per_order_limit"], category=row["category"], hidden=row["hidden"])


def _bonus(row):
    return Bonus(row["combo_id"], row["gift_id"], row["included"], row["waiting"],
                 row["id"], row["order_id"])
