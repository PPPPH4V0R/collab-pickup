# Service layer: one method per use case. It opens the transaction,
# loads domain objects through the repository, lets the domain apply the
# rules, saves the result, and returns plain dicts (the shapes promised by
# the contract). It does not know about HTTP status codes.
# Idempotency and the per-user ownership check also live here.
import hashlib
import json
import secrets
import time
from datetime import datetime, timezone
from app import auth, domain
from app.logs import correlation_id, log
from app.repository import DuplicateRequest


class Outcome:
    """Result of placing an order: the order, or a coded error, plus whether
    it was replayed from the idempotency record. It is stored as-is so a
    retry gets exactly the same answer."""
    def __init__(self, ok, value, code=None, replayed=False):
        self.ok, self.value, self.code, self.replayed = ok, value, code, replayed

    def stored(self):
        return {"ok": self.ok, "code": self.code, "value": self.value}


def error_body(code, message, details=None):
    """The one error shape of the contract: {code, message, details}."""
    return {"code": code, "message": message, "details": details or {}}


class OrderService:
    def __init__(self, repo):
        self.repo = repo

    # ---------- accounts ----------

    def login(self, username, password):
        with self.repo.unit_of_work() as uow:
            user = uow.find_user(username)
        if user is None or not auth.check_password(password, user["password_hash"]):
            # Same answer for "no such user" and "wrong password".
            log("login.failed", level="warning", username=username)
            raise auth.AuthError("INVALID_CREDENTIALS", "Wrong username or password.")
        return self._token(user)

    def register(self, username, password):
        """Sign up as a customer and get a token at once (no separate login)."""
        # Hash before the transaction: bcrypt is slow on purpose, and we
        # should not hold a database connection while it runs.
        user = domain.new_customer(self._new_user_id(), username, auth.hash_password(password))
        with self.repo.unit_of_work() as uow:
            if not uow.add_user(user):
                # The unique username decides between two concurrent sign-ups.
                raise domain.UsernameTaken(username=username)
        log("user.registered", user_id=user["id"])
        return self._token(user)

    def _token(self, user):
        return {"accessToken": auth.issue(user["id"], user["role"]),
                "tokenType": "Bearer", "expiresIn": auth.TOKEN_TTL_SECONDS}

    # ---------- queries ----------

    def get_menu(self):
        with self.repo.unit_of_work() as uow:
            items = uow.load_items()
            batches = uow.load_released_batches(items.keys(), lock=False)
            upcoming = uow.load_upcoming_batches(items.keys())
            gifts = uow.load_bonus_stock(items.keys(), lock=False)
            gift_releases = uow.pending_bonus_releases(items.keys())
        return {"items": [self._menu_entry(item, items, batches, gifts, upcoming, gift_releases)
                          for item in items.values()],
                "readyIfOrderedNow": _iso(domain.ready_estimate(datetime.now(timezone.utc)))}

    def list_orders(self, user_id):
        with self.repo.unit_of_work() as uow:
            return {"orders": [self._order_dto(o) for o in uow.list_orders(user_id)]}

    def get_order(self, user_id, order_id):
        with self.repo.unit_of_work() as uow:
            order = uow.get_order(order_id, user_id)
        if order is None:
            # Someone else's order looks exactly like a missing one, so the
            # caller learns nothing about which order ids exist.
            raise domain.OrderNotFound(orderId=order_id)
        return self._order_dto(order)

    # ---------- placing an order ----------

    def place_order(self, user_id, key, lines, demo_delay=0.0):
        """lines: [{"itemId": ..., "qty": ...}]. One transaction locks the
        stock rows, places the order, and stores the idempotency record,
        so a retried request can never place a second order."""
        request_hash = self._fingerprint(lines)

        def attempt():
            with self.repo.unit_of_work() as uow:
                outcome = self._place(uow, user_id, lines, lock=True, demo_delay=demo_delay)
                uow.record_outcome(user_id, key, request_hash, outcome.stored())
                return outcome                                   # COMMIT on exit
        out = self._idempotent(user_id, key, request_hash, attempt)
        log("order.placed" if out.ok else "order.refused", user_id=user_id,
            order_id=out.value.get("orderId"), code=out.code, replayed=out.replayed)
        return out

    def place_order_unsafe(self, user_id, lines, demo_delay=0.0):
        """Control group for the race demo ONLY (never called by the API).
        Exactly the same steps, except the stock rows are read without
        FOR UPDATE: concurrent orders all read the same 'remaining', and
        each writes back its own result (a lost update, i.e. overselling)."""
        with self.repo.unit_of_work() as uow:
            return self._place(uow, user_id, lines, lock=False, demo_delay=demo_delay)

    def _place(self, uow, user_id, lines, lock, demo_delay):
        wanted = [(line["itemId"], line["qty"], line.get("choices")) for line in lines]
        try:
            items = uow.load_items()
            units = domain.units_needed(wanted, items)                 # expand combos
            domain.check_per_order_limits(units, items)                # per-order limits
            domain.check_order_rules(units, items, uow.load_order_rules())   # shop rules
            batches = uow.load_released_batches(units.keys(), lock=lock)   # lock batches
            combo_ids = [item_id for item_id, *_ in wanted if items[item_id].is_combo]
            gifts = uow.load_bonus_stock(combo_ids, lock=lock)         # then lock gifts
            order = domain.place_order(self._new_order_id(), user_id, wanted, units,
                                       items, batches, gifts, datetime.now(timezone.utc))
        except domain.DomainError as err:
            return Outcome(False, error_body(err.code, err.message, err.details), err.code)
        if demo_delay:
            time.sleep(demo_delay)        # demo only: widen the gap between check and write
        uow.save_stock(batches, gifts.values())
        uow.add_order(order)
        # The intent to charge commits together with the order (or not at
        # all). No network call here: the worker charges later.
        uow.add_outbox(domain.charge_for(order, correlation_id.get()))
        return Outcome(True, self._order_dto(order))

    def _idempotent(self, user_id, key, request_hash, attempt):
        seen = self._find_outcome(user_id, key)          # fast path: seen this key before?
        if seen is None:
            try:
                return attempt()                         # records its own outcome
            except DuplicateRequest:                     # a twin request committed first;
                seen = self._find_outcome(user_id, key)  # our work was rolled back
        stored_hash, stored = seen
        if stored_hash != request_hash:
            return Outcome(False, error_body(
                "IDEMPOTENCY_KEY_REUSED",
                "This Idempotency-Key was already used with a different request."),
                "IDEMPOTENCY_KEY_REUSED")
        return Outcome(stored["ok"], stored["value"], stored["code"], replayed=True)

    def _find_outcome(self, user_id, key):
        with self.repo.unit_of_work() as uow:
            return uow.find_outcome(user_id, key)

    def _fingerprint(self, lines):
        """Bind the key to WHAT was requested: the operation and the body.
        The same key with a different body is a reuse, not a retry."""
        body = json.dumps(lines, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(f"POST /orders\n{body}".encode()).hexdigest()

    # ---------- cancelling ----------

    def cancel_order(self, user_id, order_id):
        with self.repo.unit_of_work() as uow:
            # Ownership check: looked up by id AND owner, locked so two
            # cancels of the same order (or a cancel and the payment worker)
            # cannot both act on it.
            order = uow.get_order(order_id, user_id, lock=True)
            if order is None:
                raise domain.OrderNotFound(orderId=order_id)
            if order.cancel():
                return_stock(uow, order, datetime.now(timezone.utc))
                if order.owes_refund:            # it was paid: pay the money back
                    uow.add_outbox(domain.refund_for(order, correlation_id.get()))
                uow.save_order(order)
        log("order.cancelled", user_id=user_id, order_id=order_id,
            refund_queued=order.owes_refund)
        return self._order_dto(order)

    # ---------- waitlist ----------

    def join_waitlist(self, user_id, item_id):
        with self.repo.unit_of_work() as uow:
            item = uow.load_items().get(item_id)
            if item is None:
                raise domain.ItemNotFound(itemId=item_id)
            on_sale = domain.units_left(item_id, uow.load_released_batches([item_id], lock=False))
            entry = domain.join_waitlist(item, on_sale, user_id, datetime.now(timezone.utc))
            if not uow.add_waitlist_entry(entry):        # UNIQUE (item, customer) decides
                raise domain.AlreadyOnWaitlist(itemId=item_id)
        log("waitlist.joined", user_id=user_id, item_id=item_id, entry_id=entry.id)
        return self._waitlist_dto(entry)

    def my_waitlist(self, user_id):
        with self.repo.unit_of_work() as uow:
            return {"entries": [self._waitlist_dto(e) for e in uow.list_waitlist(user_id)]}

    def leave_waitlist(self, user_id, entry_id):
        """Leave the waitlist; a unit held for you goes to the next person."""
        now = datetime.now(timezone.utc)
        with self.repo.unit_of_work() as uow:
            locked = lock_for_hold(uow, entry_id, user_id)
            if locked is None:
                raise domain.WaitlistEntryNotFound(entryId=entry_id)
            entry, batches, waitlist = locked
            if entry.leave():
                pass_on_hold(uow, entry, batches, waitlist, now)
            uow.save_waitlist_entry(entry)
        log("waitlist.left", user_id=user_id, entry_id=entry_id)
        return self._waitlist_dto(entry)

    def claim_offer(self, user_id, entry_id):
        """Order the unit held for you: an order for that one unit, paid like
        any other. The unit was already taken out of its batch when it was
        held, so no batch is touched here."""
        now = datetime.now(timezone.utc)
        with self.repo.unit_of_work() as uow:
            entry = uow.find_waitlist_entry(entry_id, user_id, lock=True)
            if entry is None:
                raise domain.WaitlistEntryNotFound(entryId=entry_id)
            item = uow.load_items()[entry.item_id]
            order = domain.order_for_offer(entry, self._new_order_id(), item, now)
            uow.add_order(order)
            uow.add_outbox(domain.charge_for(order, correlation_id.get()))
            uow.save_waitlist_entry(entry)
        log("waitlist.claimed", user_id=user_id, entry_id=entry_id, order_id=order.id)
        return self._order_dto(order)

    def _waitlist_dto(self, entry):
        return {"entryId": str(entry.id), "itemId": entry.item_id, "status": entry.status,
                "joinedAt": _iso(entry.created_at),
                "heldUntil": _iso(entry.offer_expires_at) if entry.status == domain.OFFERED
                else None}

    # ---------- staff ----------

    def add_batch(self, item_id, release_at, quantity):
        with self.repo.unit_of_work() as uow:
            item = uow.load_items().get(item_id)
            if item is None:
                raise domain.ItemNotFound(itemId=item_id)
            batch = domain.new_batch(self._new_batch_id(), item, release_at, quantity)
            uow.add_batch(batch)
        return {"batchId": batch.id, "itemId": batch.item_id,
                "releaseAt": _iso(batch.release_at),
                "quantity": batch.quantity, "remaining": batch.remaining}

    def add_menu_item(self, item_id, name, kind, price, limited, per_order_limit,
                      components, bonus_gifts, category="other"):
        """components: [{"itemId", "qty"}] or None. Returns the new menu entry."""
        parts = [(c["itemId"], c["qty"]) for c in components or []]
        with self.repo.unit_of_work() as uow:
            items = uow.load_items()
            item, gifts = domain.new_menu_item(item_id, name, kind, price, limited,
                                               per_order_limit, parts, bonus_gifts, items,
                                               category)
            if not uow.add_item(item, gifts):            # item, components, gifts: one transaction
                raise domain.ItemIdTaken(itemId=item_id)
            return self._menu_entry_now(uow, item_id)

    def add_bonus_gifts(self, item_id, quantity, release_at=None):
        """Top up a combo's gifts now, or schedule them for release_at (the
        payment worker releases them). Returns the combo's menu entry."""
        with self.repo.unit_of_work() as uow:
            item = uow.load_items().get(item_id)
            if item is None:
                raise domain.ItemNotFound(itemId=item_id)
            release = domain.schedule_bonus_gifts(item, quantity, release_at,
                                                  datetime.now(timezone.utc))
            if release is None:
                uow.add_bonus_gifts(item_id, quantity)    # one atomic UPDATE
            else:
                uow.add_bonus_release(release)
            return self._menu_entry_now(uow, item_id)

    # ---------- order rules (staff) ----------

    def order_rules(self):
        with self.repo.unit_of_work() as uow:
            return {"rules": [_rule_dto(r) for r in uow.load_order_rules()]}

    def add_order_rule(self, category, min_qty):
        rule = domain.OrderRule(None, category, min_qty)
        with self.repo.unit_of_work() as uow:
            uow.add_order_rule(rule)
        log("order_rule.added", rule_id=rule.id, category=category, min_qty=min_qty)
        return _rule_dto(rule)

    def remove_order_rule(self, rule_id):
        """Switch the rule off (it stays on record)."""
        with self.repo.unit_of_work() as uow:
            rule = uow.deactivate_order_rule(rule_id)
        if rule is None:
            raise domain.OrderRuleNotFound(ruleId=rule_id)
        log("order_rule.removed", rule_id=rule_id)
        return _rule_dto(rule)

    def orders_in_progress(self):
        """The staff queue: paid orders not picked up yet, oldest first."""
        with self.repo.unit_of_work() as uow:
            active = uow.orders_in_progress()
        return {"orders": [self._staff_order_dto(o, username) for o, username in active]}

    def advance_order(self, order_id):
        """Staff move an order one pickup step on."""
        with self.repo.unit_of_work() as uow:
            order = uow.lock_order(order_id)          # a cancel cannot slip in between
            if order is None:
                raise domain.OrderNotFound(orderId=order_id)
            order.advance()
            uow.save_order(order)
            username = uow.username_of(order.user_id)
        log("order.advanced", order_id=order_id, status=order.status)
        return self._staff_order_dto(order, username)

    def orders_needing_attention(self):
        """Refunds that failed for good, and payments we could not confirm
        either way: a person checks these with the provider."""
        with self.repo.unit_of_work() as uow:
            flagged = uow.orders_needing_attention()
        return {"orders": [{"orderId": o.id, "customer": username, "status": o.status,
                            "total": _money(o.total), "currency": o.currency,
                            "chargeId": o.charge_id, "createdAt": _iso(o.created_at)}
                           for o, username in flagged]}

    def _menu_entry_now(self, uow, item_id):
        items = uow.load_items()
        batches = uow.load_released_batches(items.keys(), lock=False)
        upcoming = uow.load_upcoming_batches(items.keys())
        gifts = uow.load_bonus_stock([item_id], lock=False)
        gift_releases = uow.pending_bonus_releases([item_id])
        return self._menu_entry(items[item_id], items, batches, gifts, upcoming, gift_releases)

    # ---------- ids and DTOs: the shapes the contract promises ----------

    def _new_order_id(self):
        return f"ord_{secrets.token_hex(8)}"      # random, so ids cannot be guessed

    def _new_user_id(self):
        return f"u-{secrets.token_hex(6)}"

    def _new_batch_id(self):
        return f"b-{secrets.token_hex(4)}"

    def _menu_entry(self, item, items, batches, gifts, upcoming, gift_releases):
        next_batch = domain.next_release(item, upcoming, gift_releases)
        entry = {"id": item.id, "name": item.name, "kind": item.kind, "category": item.category,
                 "price": _money(item.price), "perOrderLimit": item.per_order_limit,
                 "available": domain.available(item, items, batches),
                 "nextRelease": _iso(next_batch) if next_batch else None}
        if item.is_combo:
            gift = gifts.get(item.id)
            entry["components"] = [{"itemId": i, "qty": q} for i, q in item.components.items()]
            entry["choices"] = [{"slot": slot, "default": allowed[0], "options": allowed}
                                for slot, allowed in item.choices.items()]
            entry["bonusRemaining"] = gift.remaining if gift else 0
            entry["bonusAvailable"] = gift is not None and gift.remaining > 0
            release = domain.next_bonus_release(item, gift_releases)
            entry["nextBonusGifts"] = release.quantity if release else None
        return entry

    def _staff_order_dto(self, order, username):
        return {**self._order_dto(order), "customer": username}

    def _order_dto(self, order):
        return {
            "orderId": order.id,
            "status": order.status,
            "total": _money(order.total),
            "currency": order.currency,
            "paymentDueBy": _iso(order.payment_due_by),
            "readyBy": _iso(order.ready_estimate),
            "createdAt": _iso(order.created_at),
            "lines": [{"itemId": l.item_id, "qty": l.qty, "unitPrice": _money(l.unit_price),
                       "choices": l.choices} for l in order.lines],
            "claimedUnits": [{"itemId": c.item_id, "batchId": c.batch_id, "qty": c.qty}
                             for c in order.claims],
            "bonus": [{"comboId": b.combo_id, "included": b.included,
                       "message": "Bonus gift included." if b.included
                       else "Bonus gifts for this combo have run out."}
                      for b in order.bonuses],
        }


def return_stock(uow, order, now):
    """Give an order's units and bonus gifts back, in our own database, and
    hand each returned unit straight to the first person waiting for it.
    Lock order: batches, then gifts, then the waitlist (as everywhere)."""
    batches = uow.lock_batches(c.batch_id for c in order.claims)
    gifts = uow.load_bonus_stock((b.combo_id for b in order.bonuses if b.included), lock=True)
    waitlist = uow.lock_waitlist({c.item_id for c in order.claims})
    domain.give_back(order, batches, gifts)
    offered = domain.offer_returned_units(order, batches, waitlist, now)
    uow.save_stock(batches.values(), gifts.values())
    for entry in offered:
        uow.save_waitlist_entry(entry)
        log("waitlist.offered", entry_id=entry.id, item_id=entry.item_id, user_id=entry.user_id)


def lock_for_hold(uow, entry_id, user_id=None):
    """Lock what a held unit touches, in the usual order: the item's batches,
    then its waitlist. Returns (entry read again under the locks, batches by
    id, the open entries oldest first), or None if there is no such entry."""
    entry = uow.find_waitlist_entry(entry_id, user_id)
    if entry is None:
        return None
    batches = {b.id: b for b in uow.load_released_batches([entry.item_id], lock=True)}
    waitlist = uow.lock_waitlist([entry.item_id])
    return uow.find_waitlist_entry(entry_id, user_id), batches, waitlist


def pass_on_hold(uow, entry, batches, waitlist, now):
    """The unit `entry` held goes to the next person waiting, or back on sale."""
    batch = batches[entry.batch_id]
    others = [e for e in waitlist if e.id != entry.id]
    next_entry = domain.pass_on(batch, entry.item_id, others, now)
    if next_entry is None:
        uow.save_stock([batch], [])
    else:
        uow.save_waitlist_entry(next_entry)
        log("waitlist.offered", entry_id=next_entry.id, item_id=next_entry.item_id,
            user_id=next_entry.user_id)


def _rule_dto(rule):
    return {"ruleId": str(rule.id), "category": rule.category, "minQty": rule.min_qty,
            "active": rule.active}


def _money(amount):
    return f"{amount:.2f}"


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
