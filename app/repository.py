# Data layer as an interface: what the service layer may ask of storage.
# The service depends only on these abstract classes. Two implementations:
#   postgres_repository.py -- PostgreSQL, the real one (row locks, SQL)
#   memory_repository.py   -- dictionaries, the test double
# main.py is the only place that chooses which one runs.
from abc import ABC, abstractmethod


class DuplicateRequest(Exception):
    """Another request with the same idempotency key committed first.
    Our transaction is rolled back; the caller replays the winner's outcome."""


class DuplicateGift(Exception):
    """A new combo's own gift id is taken already; nothing is inserted."""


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
        """Every menu entry with its combo components, hidden ones too:
        {item_id: Item}."""

    @abstractmethod
    def lock_item(self, item_id):
        """This menu entry (without its parts), its row locked until commit,
        or None. Hiding an item and editing a combo lock it first, so two of
        them on one item happen one after the other."""

    @abstractmethod
    def set_item_hidden(self, item_id, hidden): ...

    @abstractmethod
    def item_names(self):
        """{item_id: name} of every item, hidden ones too (old orders and
        combos may refer to them)."""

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
    def load_gifts(self, gift_ids, lock):
        """These gifts, locked in gift_id order when lock=True (always after
        the batch rows): {gift_id: Gift}."""

    @abstractmethod
    def list_gifts(self):
        """Every gift, by id."""

    @abstractmethod
    def add_gift(self, gift):
        """Insert a gift; returns False (and inserts nothing) if the id is
        already taken, also by a concurrent transaction."""

    @abstractmethod
    def save_stock(self, batches, gifts):
        """Write back the remaining counts of these batches and gifts."""

    @abstractmethod
    def add_batch(self, batch): ...

    @abstractmethod
    def add_item(self, item, own_gift):
        """Insert a menu item, its combo components and choices, its links
        to gifts and (for a combo given a gift of its own) that gift. Returns
        False (and inserts nothing) if the id is already taken, also
        concurrently."""

    @abstractmethod
    def add_bonus_release(self, release):
        """Save a scheduled BonusRelease (sets release.id)."""

    @abstractmethod
    def pending_bonus_releases(self, gift_ids):
        """Releases of these gifts not made yet, earliest first."""

    @abstractmethod
    def due_bonus_release_ids(self, now):
        """Ids of releases whose time has come and that are not made yet."""

    @abstractmethod
    def mark_bonus_release_done(self, release_id, now):
        """Mark one release as made, exactly once. Returns the BonusRelease,
        or None if it was already made (by another worker). The caller adds
        its gifts in the same transaction."""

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

    # ---------- the gift waitlist: Bonus rows that wait for a gift ----------

    @abstractmethod
    def lock_waiting_bonuses(self, gift_ids):
        """The rows waiting for these gifts, locked, by id (the order of each
        gift's line). Always locked after the gift rows."""

    @abstractmethod
    def lock_order_bonuses(self, order_id):
        """This order's Bonus rows, locked, by id."""

    @abstractmethod
    def save_bonuses(self, bonuses):
        """Write back included and waiting."""

    @abstractmethod
    def waiting_ahead(self, bonus_ids):
        """{bonus id: how many rows wait ahead of it for the same gift}."""

    @abstractmethod
    def waitlist_lengths(self, gift_ids):
        """{gift id: how many rows wait for it}."""

    @abstractmethod
    def list_waiting(self, user_id):
        """[(Bonus, order placed at)]: the customer's units waiting for a gift."""

    @abstractmethod
    def find_bonus(self, bonus_id, user_id, lock=False):
        """(Bonus, order placed at), only if its order is user_id's; or None."""

    # ---------- idempotency records ----------

    @abstractmethod
    def find_outcome(self, user_id, key):
        """(request_hash, stored outcome) or None."""

    @abstractmethod
    def record_outcome(self, user_id, key, request_hash, outcome):
        """Store the outcome in this transaction; raises DuplicateRequest if
        another request already holds (user_id, key)."""
