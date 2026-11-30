# The in-memory implementation of the repository interface: the test double.
# All data sits in dictionaries. A unit of work copies the data when it
# starts, works on that copy, and on commit makes the copy the new data;
# on rollback the copy is simply thrown away. Every read hands out a fresh
# copy of the object, so a change the service does not save is lost, just
# as with a database row.
import copy
from datetime import datetime, timezone
from app.domain import IN_PROGRESS, OUTBOX_PENDING, PENDING_PAYMENT
from app.repository import DuplicateGift, DuplicateRequest, Repository, UnitOfWork


class MemoryRepository(Repository):
    def __init__(self, users=(), items=(), batches=(), gifts=()):
        """users: dicts with id, username, password_hash, role;
        items, batches, gifts: domain objects."""
        self.data = {
            "users": {u["username"]: dict(u) for u in users},
            "items": {i.id: i for i in items},
            "batches": {b.id: b for b in batches},
            "gifts": {g.id: g for g in gifts},
            "orders": {},
            "outcomes": {},              # (user_id, key) -> (request_hash, outcome)
            "outbox": {},                # entry id -> OutboxEntry
            "gift_releases": {},         # release id -> BonusRelease
            "rules": {},                 # rule id -> OrderRule
            "last_bonus_id": 0,          # Bonus rows get ids in order, like a table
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

    def lock_item(self, item_id):
        return copy.deepcopy(self.data["items"].get(item_id))

    def set_item_hidden(self, item_id, hidden):
        self.data["items"][item_id].hidden = hidden

    def item_names(self):
        return {i.id: i.name for i in self.data["items"].values()}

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

    def load_gifts(self, gift_ids, lock):
        return {i: copy.deepcopy(self.data["gifts"][i])
                for i in sorted(gift_ids) if i in self.data["gifts"]}

    def list_gifts(self):
        return copy.deepcopy(sorted(self.data["gifts"].values(), key=lambda g: g.id))

    def add_gift(self, gift):
        if gift.id in self.data["gifts"]:
            return False
        self.data["gifts"][gift.id] = copy.deepcopy(gift)
        return True

    def save_stock(self, batches, gifts):
        for b in batches:
            self.data["batches"][b.id] = copy.deepcopy(b)
        for g in gifts:
            self.data["gifts"][g.id] = copy.deepcopy(g)

    def add_batch(self, batch):
        self.data["batches"][batch.id] = copy.deepcopy(batch)

    def add_item(self, item, own_gift):
        if item.id in self.data["items"]:
            return False
        if own_gift is not None and not self.add_gift(own_gift):
            raise DuplicateGift()
        self.data["items"][item.id] = copy.deepcopy(item)
        return True

    def add_bonus_release(self, release):
        release.id = len(self.data["gift_releases"]) + 1
        self.data["gift_releases"][release.id] = copy.deepcopy(release)

    def pending_bonus_releases(self, gift_ids):
        wanted = set(gift_ids)
        pending = [r for r in self.data["gift_releases"].values()
                   if r.gift_id in wanted and r.released_at is None]
        return copy.deepcopy(sorted(pending, key=lambda r: (r.release_at, r.id)))

    def due_bonus_release_ids(self, now):
        return sorted(r.id for r in self.data["gift_releases"].values()
                      if r.released_at is None and r.release_at <= now)

    def mark_bonus_release_done(self, release_id, now):
        release = self.data["gift_releases"][release_id]
        if release.released_at is not None:
            return None
        release.released_at = now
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
        for bonus in order.bonuses:               # ids from one counter, like a sequence
            self.data["last_bonus_id"] += 1
            bonus.id, bonus.order_id = self.data["last_bonus_id"], order.id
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

    # ---------- the gift waitlist: Bonus rows that wait for a gift ----------

    def _all_bonuses(self):
        return sorted((b for o in self.data["orders"].values() for b in o.bonuses),
                      key=lambda b: b.id)

    def lock_waiting_bonuses(self, gift_ids):
        wanted = set(gift_ids)
        return copy.deepcopy([b for b in self._all_bonuses()
                              if b.waiting and b.gift_id in wanted])

    def lock_order_bonuses(self, order_id):
        return copy.deepcopy(self.data["orders"][order_id].bonuses)

    def save_bonuses(self, bonuses):
        for saved in bonuses:
            order = self.data["orders"][saved.order_id]
            order.bonuses = [copy.deepcopy(saved) if b.id == saved.id else b
                             for b in order.bonuses]

    def waiting_ahead(self, bonus_ids):
        everyone = self._all_bonuses()
        mine = [b for b in everyone if b.id in set(bonus_ids)]
        return {b.id: sum(1 for w in everyone
                          if w.waiting and w.gift_id == b.gift_id and w.id < b.id)
                for b in mine}

    def waitlist_lengths(self, gift_ids):
        lengths = {}
        for b in self._all_bonuses():
            if b.waiting and b.gift_id in set(gift_ids):
                lengths[b.gift_id] = lengths.get(b.gift_id, 0) + 1
        return lengths

    def list_waiting(self, user_id):
        return [(copy.deepcopy(b), self.data["orders"][b.order_id].created_at)
                for b in self._all_bonuses()
                if b.waiting and self.data["orders"][b.order_id].user_id == user_id]

    def find_bonus(self, bonus_id, user_id, lock=False):
        for b in self._all_bonuses():
            order = self.data["orders"][b.order_id]
            if b.id == bonus_id and order.user_id == user_id:
                return copy.deepcopy(b), order.created_at
        return None

    # ---------- idempotency records ----------

    def find_outcome(self, user_id, key):
        return copy.deepcopy(self.data["outcomes"].get((user_id, key)))

    def record_outcome(self, user_id, key, request_hash, outcome):
        if (user_id, key) in self.data["outcomes"]:
            raise DuplicateRequest()
        self.data["outcomes"][(user_id, key)] = (request_hash, copy.deepcopy(outcome))
