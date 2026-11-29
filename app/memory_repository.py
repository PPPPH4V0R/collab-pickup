# The in-memory implementation of the repository interface: the test double.
# All data sits in dictionaries. A unit of work copies the data when it
# starts, works on that copy, and on commit makes the copy the new data;
# on rollback the copy is simply thrown away. Every read hands out a fresh
# copy of the object, so a change the service does not save is lost, just
# as with a database row.
import copy
from datetime import datetime, timezone
from app.domain import IN_PROGRESS, OFFERED, OUTBOX_PENDING, PENDING_PAYMENT, WAITING
from app.repository import DuplicateRequest, Repository, UnitOfWork


class MemoryRepository(Repository):
    def __init__(self, users=(), items=(), batches=(), bonus_stocks=()):
        """users: dicts with id, username, password_hash, role;
        items, batches, bonus_stocks: domain objects."""
        self.data = {
            "users": {u["username"]: dict(u) for u in users},
            "items": {i.id: i for i in items},
            "batches": {b.id: b for b in batches},
            "bonus": {s.combo_id: s for s in bonus_stocks},
            "orders": {},
            "outcomes": {},              # (user_id, key) -> (request_hash, outcome)
            "outbox": {},                # entry id -> OutboxEntry
            "waitlist": {},              # entry id -> WaitlistEntry
            "gift_releases": {},         # release id -> BonusRelease
            "rules": {},                 # rule id -> OrderRule
        }

    def unit_of_work(self):
        return MemoryUnitOfWork(self)


class MemoryUnitOfWork(UnitOfWork):
    # The lock arguments are ignored: these tests run on one thread, so
    # nothing can interleave. Correctness under concurrency is proven on
    # PostgreSQL (postgres_repository.py and scripts/race.py).

    def __init__(self, repo):
        self.repo = repo

    def __enter__(self):
        self.data = copy.deepcopy(self.repo.data)
        return self

    def commit(self):
        self.repo.data = self.data

    def rollback(self):
        pass                              # the copy is discarded

    # ---------- health and users ----------

    def ping(self):
        pass

    def find_user(self, username):
        return copy.deepcopy(self.data["users"].get(username))

    def username_of(self, user_id):
        return next((u["username"] for u in self.data["users"].values()
                     if u["id"] == user_id), None)

    def add_user(self, user):
        if user["username"] in self.data["users"]:
            return False
        self.data["users"][user["username"]] = dict(user)
        return True

    # ---------- menu and stock ----------

    def load_items(self):
        return copy.deepcopy(self.data["items"])

    def load_released_batches(self, item_ids, lock):
        now = datetime.now(timezone.utc)
        wanted = set(item_ids)
        batches = [b for b in self.data["batches"].values()
                   if b.item_id in wanted and b.release_at <= now]
        batches.sort(key=lambda b: (b.item_id, b.release_at, b.id))
        return copy.deepcopy(batches)

    def load_upcoming_batches(self, item_ids):
        now = datetime.now(timezone.utc)
        wanted = set(item_ids)
        batches = [b for b in self.data["batches"].values()
                   if b.item_id in wanted and b.release_at > now]
        batches.sort(key=lambda b: (b.item_id, b.release_at, b.id))
        return copy.deepcopy(batches)

    def lock_batches(self, batch_ids):
        return {i: copy.deepcopy(self.data["batches"][i]) for i in batch_ids}

    def load_bonus_stock(self, combo_ids, lock):
        return {i: copy.deepcopy(self.data["bonus"][i])
                for i in combo_ids if i in self.data["bonus"]}

    def save_stock(self, batches, bonus_stocks):
        for b in batches:
            self.data["batches"][b.id] = copy.deepcopy(b)
        for s in bonus_stocks:
            self.data["bonus"][s.combo_id] = copy.deepcopy(s)

    def add_batch(self, batch):
        self.data["batches"][batch.id] = copy.deepcopy(batch)

    def add_item(self, item, bonus_stock):
        if item.id in self.data["items"]:
            return False
        self.data["items"][item.id] = copy.deepcopy(item)
        if bonus_stock is not None:
            self.data["bonus"][bonus_stock.combo_id] = copy.deepcopy(bonus_stock)
        return True

    def add_bonus_gifts(self, combo_id, quantity):
        self.data["bonus"][combo_id].remaining += quantity
        return self.data["bonus"][combo_id].remaining

    def add_bonus_release(self, release):
        release.id = len(self.data["gift_releases"]) + 1
        self.data["gift_releases"][release.id] = copy.deepcopy(release)

    def pending_bonus_releases(self, combo_ids):
        wanted = set(combo_ids)
        pending = [r for r in self.data["gift_releases"].values()
                   if r.combo_id in wanted and r.released_at is None]
        return copy.deepcopy(sorted(pending, key=lambda r: (r.release_at, r.id)))

    def due_bonus_release_ids(self, now):
        return sorted(r.id for r in self.data["gift_releases"].values()
                      if r.released_at is None and r.release_at <= now)

    def release_bonus_gifts(self, release_id, now):
        release = self.data["gift_releases"][release_id]
        if release.released_at is not None:
            return None
        release.released_at = now
        self.add_bonus_gifts(release.combo_id, release.quantity)
        return copy.deepcopy(release)

    def load_order_rules(self):
        return copy.deepcopy([r for r in self.data["rules"].values() if r.active])

    def add_order_rule(self, rule):
        rule.id = len(self.data["rules"]) + 1
        self.data["rules"][rule.id] = copy.deepcopy(rule)

    def deactivate_order_rule(self, rule_id):
        rule = self.data["rules"].get(rule_id)
        if rule is None or not rule.active:
            return None
        rule.active = False
        return copy.deepcopy(rule)

    # ---------- orders ----------

    def add_order(self, order):
        self.data["orders"][order.id] = copy.deepcopy(order)

    def get_order(self, order_id, user_id, lock=False):
        order = self.data["orders"].get(order_id)
        if order is None or order.user_id != user_id:     # by id AND owner
            return None
        return copy.deepcopy(order)

    def list_orders(self, user_id):
        mine = [o for o in self.data["orders"].values() if o.user_id == user_id]
        mine.sort(key=lambda o: o.created_at, reverse=True)
        return copy.deepcopy(mine)

    def save_order(self, order):
        self.data["orders"][order.id] = copy.deepcopy(order)

    # ---------- outbox: payment calls we owe ----------

    def add_outbox(self, entry):
        entry = copy.deepcopy(entry)
        entry.id = len(self.data["outbox"]) + 1
        self.data["outbox"][entry.id] = entry

    def claim_outbox(self, now, lease, limit):
        due = [e for e in sorted(self.data["outbox"].values(), key=lambda e: e.id)
               if e.status == OUTBOX_PENDING
               and (e.next_attempt_at is None or e.next_attempt_at <= now)][:limit]
        for entry in due:
            entry.next_attempt_at = now + lease
        return copy.deepcopy(due)

    def save_outbox(self, entry):
        self.data["outbox"][entry.id] = copy.deepcopy(entry)

    # ---------- for the payment worker and staff ----------

    def find_order(self, order_id):
        return copy.deepcopy(self.data["orders"].get(order_id))

    def lock_order(self, order_id):
        return copy.deepcopy(self.data["orders"].get(order_id))

    def overdue_order_ids(self, now):
        return sorted(o.id for o in self.data["orders"].values()
                      if o.status == PENDING_PAYMENT and o.payment_due_by <= now)

    def orders_in_progress(self):
        names = {u["id"]: u["username"] for u in self.data["users"].values()}
        active = sorted((o for o in self.data["orders"].values() if o.status in IN_PROGRESS),
                        key=lambda o: o.created_at)
        return [(copy.deepcopy(o), names.get(o.user_id)) for o in active]

    def orders_needing_attention(self):
        names = {u["id"]: u["username"] for u in self.data["users"].values()}
        flagged = sorted((o for o in self.data["orders"].values() if o.needs_attention),
                         key=lambda o: o.created_at)
        return [(copy.deepcopy(o), names.get(o.user_id)) for o in flagged]

    # ---------- waitlist ----------

    def add_waitlist_entry(self, entry):
        if any(e.item_id == entry.item_id and e.user_id == entry.user_id
               and e.status in (WAITING, OFFERED) for e in self.data["waitlist"].values()):
            return False
        entry.id = len(self.data["waitlist"]) + 1
        self.data["waitlist"][entry.id] = copy.deepcopy(entry)
        return True

    def find_waitlist_entry(self, entry_id, user_id=None, lock=False):
        entry = self.data["waitlist"].get(entry_id)
        if entry is None or (user_id is not None and entry.user_id != user_id):
            return None
        return copy.deepcopy(entry)

    def lock_waitlist(self, item_ids):
        wanted = set(item_ids)
        entries = [e for e in self.data["waitlist"].values()
                   if e.item_id in wanted and e.status in (WAITING, OFFERED)]
        entries.sort(key=lambda e: (e.item_id, e.created_at, e.id))
        return copy.deepcopy(entries)

    def save_waitlist_entry(self, entry):
        self.data["waitlist"][entry.id] = copy.deepcopy(entry)

    def list_waitlist(self, user_id):
        mine = [e for e in self.data["waitlist"].values() if e.user_id == user_id]
        mine.sort(key=lambda e: (e.created_at, e.id), reverse=True)
        return copy.deepcopy(mine)

    def lapsed_offer_ids(self, now):
        return sorted(e.id for e in self.data["waitlist"].values()
                      if e.status == OFFERED and e.offer_expires_at <= now)

    # ---------- idempotency records ----------

    def find_outcome(self, user_id, key):
        return copy.deepcopy(self.data["outcomes"].get((user_id, key)))

    def record_outcome(self, user_id, key, request_hash, outcome):
        if (user_id, key) in self.data["outcomes"]:
            raise DuplicateRequest()
        self.data["outcomes"][(user_id, key)] = (request_hash, copy.deepcopy(outcome))
