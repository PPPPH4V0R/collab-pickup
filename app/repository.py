# Data layer as an interface: what the service layer may ask of storage.
# The service depends only on these abstract classes. Two implementations:
#   postgres_repository.py -- PostgreSQL, the real one (row locks, SQL)
#   memory_repository.py   -- dictionaries, the test double
# main.py is the only place that chooses which one runs.
from abc import ABC, abstractmethod


class DuplicateRequest(Exception):
    """Another request with the same idempotency key committed first.
    Our transaction is rolled back; the caller replays the winner's outcome."""


class Repository(ABC):
    @abstractmethod
    def unit_of_work(self):
        """A new UnitOfWork (one transaction)."""


class UnitOfWork(ABC):
    """One use case, one transaction: everything done through it commits
    together when the with-block ends normally, and is rolled back when an
    exception escapes. Lock order, wherever lock=True: batches first, then
    bonus gifts (cancel locks its order row before both)."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *args):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False                      # let the exception continue

    @abstractmethod
    def commit(self): ...

    @abstractmethod
    def rollback(self): ...

    # ---------- health and users ----------

    @abstractmethod
    def ping(self):
        """Fails if the storage cannot be reached."""

    @abstractmethod
    def find_user(self, username):
        """{"id", "username", "password_hash", "role"} or None."""

    @abstractmethod
    def username_of(self, user_id):
        """The username of this user id, or None."""

    @abstractmethod
    def add_user(self, user):
        """Insert the user; returns False (and inserts nothing) if the
        username is already taken, also by a concurrent transaction."""

    # ---------- menu and stock ----------

    @abstractmethod
    def load_items(self):
        """Every menu entry with its combo components: {item_id: Item}."""

    @abstractmethod
    def load_released_batches(self, item_ids, lock):
        """Batches of these items already on sale, ordered by item_id,
        release_at, id. lock=True: rivals wait until we commit."""

    @abstractmethod
    def load_upcoming_batches(self, item_ids):
        """Batches of these items not on sale yet, earliest first (no lock)."""

    @abstractmethod
    def lock_batches(self, batch_ids):
        """These batches, locked, in the same order: {batch_id: Batch}."""

    @abstractmethod
    def load_bonus_stock(self, combo_ids, lock):
        """Bonus gift counts by combo_id order: {combo_id: BonusStock}."""

    @abstractmethod
    def save_stock(self, batches, bonus_stocks):
        """Write back the remaining counts."""

    @abstractmethod
    def add_batch(self, batch): ...

    @abstractmethod
    def add_item(self, item, bonus_stock):
        """Insert a menu item, its combo components and (for a combo) its gift
        row. Returns False (and inserts nothing) if the id is already taken,
        also by a concurrent transaction."""

    @abstractmethod
    def add_bonus_gifts(self, combo_id, quantity):
        """Add gifts in one atomic step (no read-then-write, so a concurrent
        order cannot be lost). Returns the new remaining count."""

    @abstractmethod
    def add_bonus_release(self, release):
        """Save a scheduled BonusRelease (sets release.id)."""

    @abstractmethod
    def pending_bonus_releases(self, combo_ids):
        """Releases of these combos not made yet, earliest first."""

    @abstractmethod
    def due_bonus_release_ids(self, now):
        """Ids of releases whose time has come and that are not made yet."""

    @abstractmethod
    def release_bonus_gifts(self, release_id, now):
        """Make one release, exactly once: mark it released and add its gifts
        to the combo's count in one atomic step. Returns the BonusRelease, or
        None if it was already released (by another worker)."""

    @abstractmethod
    def load_order_rules(self):
        """The active order rules: [OrderRule]."""

    @abstractmethod
    def add_order_rule(self, rule):
        """Save it and set rule.id."""

    @abstractmethod
    def deactivate_order_rule(self, rule_id):
        """Switch an active rule off; returns it, or None if there is none."""

    # ---------- orders ----------

    @abstractmethod
    def add_order(self, order):
        """The order with its lines, claims and bonuses."""

    @abstractmethod
    def get_order(self, order_id, user_id, lock=False):
        """The order only if it belongs to user_id, else None."""

    @abstractmethod
    def list_orders(self, user_id):
        """The user's orders, newest first."""

    @abstractmethod
    def save_order(self, order):
        """Write back its status, charge id and needs_attention flag."""

    # ---------- outbox: payment calls we owe ----------

    @abstractmethod
    def add_outbox(self, entry):
        """Queue an OutboxEntry; it commits with the rest of this transaction."""

    @abstractmethod
    def claim_outbox(self, now, lease, limit):
        """Up to `limit` pending entries that are due, oldest first, skipping
        rows another worker has locked. Each one's next_attempt_at is pushed
        `lease` into the future, so after we commit no other worker takes it
        while we call the provider; if we crash, it is due again after the
        lease. Returns [OutboxEntry]."""

    @abstractmethod
    def save_outbox(self, entry):
        """Write back its status, attempts, next_attempt_at and last_error."""

    # ---------- for the payment worker and staff ----------

    @abstractmethod
    def find_order(self, order_id):
        """Any customer's order by id, not locked, or None (worker only)."""

    @abstractmethod
    def lock_order(self, order_id):
        """Any customer's order by id, locked (FOR UPDATE), or None.
        Only the worker uses it; customers go through get_order."""

    @abstractmethod
    def overdue_order_ids(self, now):
        """Ids of orders still awaiting payment after their payment window."""

    @abstractmethod
    def orders_in_progress(self):
        """[(Order, username)] for paid orders not picked up yet, oldest first."""

    @abstractmethod
    def orders_needing_attention(self):
        """[(Order, username)] for orders whose refund failed for good."""

    # ---------- waitlist ----------

    @abstractmethod
    def add_waitlist_entry(self, entry):
        """Insert it and set entry.id; returns False (and inserts nothing) if
        this customer already has an open (WAITING or OFFERED) entry for
        this item, also one inserted by a concurrent transaction."""

    @abstractmethod
    def find_waitlist_entry(self, entry_id, user_id=None, lock=False):
        """The entry (only if it is user_id's, when given), or None."""

    @abstractmethod
    def lock_waitlist(self, item_ids):
        """The open entries (WAITING or OFFERED) for these items, locked,
        oldest first per item. Always locked after the batches and gifts."""

    @abstractmethod
    def save_waitlist_entry(self, entry):
        """Write back its status, batch_id and offer_expires_at."""

    @abstractmethod
    def list_waitlist(self, user_id):
        """The customer's entries, newest first."""

    @abstractmethod
    def lapsed_offer_ids(self, now):
        """Ids of OFFERED entries whose hold has run out."""

    # ---------- idempotency records ----------

    @abstractmethod
    def find_outcome(self, user_id, key):
        """(request_hash, stored outcome) or None."""

    @abstractmethod
    def record_outcome(self, user_id, key, request_hash, outcome):
        """Store the outcome in this transaction; raises DuplicateRequest if
        another request already holds (user_id, key)."""
