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
            lines = uow.waitlist_lengths(items.keys())
        return {"items": [self._menu_entry(item, items, batches, gifts, upcoming, gift_releases,
                                           lines)
                          for item in items.values()],
                "readyIfOrderedNow": _iso(domain.ready_estimate(datetime.now(timezone.utc)))}

    def list_orders(self, user_id):
        with self.repo.unit_of_work() as uow:
            orders = uow.list_orders(user_id)
            ahead = _places_in_line(uow, orders)
        return {"orders": [self._order_dto(o, ahead) for o in orders]}

    def get_order(self, user_id, order_id):
        with self.repo.unit_of_work() as uow:
            order = uow.get_order(order_id, user_id)
            if order is None:
                # Someone else's order looks exactly like a missing one, so the
                # caller learns nothing about which order ids exist.
                raise domain.OrderNotFound(orderId=order_id)
            ahead = _places_in_line(uow, [order])
        return self._order_dto(order, ahead)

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
        wanted = [(line["itemId"], line["qty"], line.get("choices"), line.get("waitForGift"))
                  for line in lines]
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
        return Outcome(True, self._order_dto(order, _places_in_line(uow, [order])))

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
                return_stock(uow, order)
                if order.owes_refund:            # it was paid: pay the money back
                    uow.add_outbox(domain.refund_for(order, correlation_id.get()))
                uow.save_order(order)
        log("order.cancelled", user_id=user_id, order_id=order_id,
            refund_queued=order.owes_refund)
        return self._order_dto(order, {})

    # ---------- the gift waitlist ----------

    def my_gift_waitlist(self, user_id):
        """The customer's combo units waiting for a bonus gift, with how many
        units of the same combo wait ahead of each."""
        with self.repo.unit_of_work() as uow:
            waiting = uow.list_waiting(user_id)
            ahead = uow.waiting_ahead([b.id for b, _ in waiting])
        return {"entries": [_waitlist_dto(b, placed_at, ahead) for b, placed_at in waiting]}

    def leave_gift_waitlist(self, user_id, entry_id):
        """Stop waiting for a gift. Only this one row is locked: leaving does
        not touch the stock, and if a gift came first, it stays."""
        with self.repo.unit_of_work() as uow:
            found = uow.find_bonus(entry_id, user_id, lock=True)
            if found is None:
                raise domain.WaitlistEntryNotFound(entryId=entry_id)
            bonus, placed_at = found
            bonus.leave()
            uow.save_bonuses([bonus])
        log("gift_waitlist.left", user_id=user_id, entry_id=entry_id)
        return _waitlist_dto(bonus, placed_at, {})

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
                      components, bonus_gifts, category="other", clear_waitlist_on_restock=None):
        """components: [{"itemId", "qty"}] or None. Returns the new menu entry."""
        parts = [(c["itemId"], c["qty"]) for c in components or []]
        with self.repo.unit_of_work() as uow:
            items = uow.load_items()
            item, gifts = domain.new_menu_item(item_id, name, kind, price, limited,
                                               per_order_limit, parts, bonus_gifts, items,
                                               category, clear_waitlist_on_restock)
            if not uow.add_item(item, gifts):            # item, components, gifts: one transaction
                raise domain.ItemIdTaken(itemId=item_id)
            return self._menu_entry_now(uow, item_id)

    def add_bonus_gifts(self, item_id, quantity, release_at=None):
        """Top up a combo's gifts now (by the combo's restock rule), or
        schedule them for release_at (the payment worker releases them, by
        the same rule). Returns the combo's menu entry and where the gifts
        went now."""
        given = cleared = []
        with self.repo.unit_of_work() as uow:
            item = uow.load_items().get(item_id)
            if item is None:
                raise domain.ItemNotFound(itemId=item_id)
            release = domain.schedule_bonus_gifts(item, quantity, release_at,
                                                  datetime.now(timezone.utc))
            if release is None:
                given, cleared = restock(uow, item_id, quantity)
            else:
                uow.add_bonus_release(release)
            entry = self._menu_entry_now(uow, item_id)
        added_now = release is None
        return {**entry, "toWaitlist": len(given),
                "toStock": quantity - len(given) if added_now else 0,
                "waitlistCleared": added_now and entry["waitlistClearedOnRestock"]}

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
            if order.status == domain.PICKED_UP:
                # Picked up: whoever has gone home stops waiting for a gift.
                order.bonuses = uow.lock_order_bonuses(order.id)
                uow.save_bonuses(domain.leave_gift_waitlist(order))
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
        lines = uow.waitlist_lengths([item_id])
        return self._menu_entry(items[item_id], items, batches, gifts, upcoming, gift_releases,
                                lines)

    # ---------- ids and DTOs: the shapes the contract promises ----------

    def _new_order_id(self):
        return f"ord_{secrets.token_hex(8)}"      # random, so ids cannot be guessed

    def _new_user_id(self):
        return f"u-{secrets.token_hex(6)}"

    def _new_batch_id(self):
        return f"b-{secrets.token_hex(4)}"

    def _menu_entry(self, item, items, batches, gifts, upcoming, gift_releases, lines):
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
            entry["giftWaitlistLength"] = lines.get(item.id, 0)
            entry["waitlistClearedOnRestock"] = gift is not None and gift.clear_waitlist_on_restock
        return entry

    def _staff_order_dto(self, order, username):
        return {**self._order_dto(order, {}), "customer": username}

    def _order_dto(self, order, ahead):
        """ahead: {bonus id: units waiting ahead of it} for its waiting units."""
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
            "bonus": [{"comboId": b.combo_id, "included": b.included, "waiting": b.waiting,
                       "ahead": ahead.get(b.id) if b.waiting else None,
                       "message": "Bonus gift included." if b.included
                       else "Waiting for a returned gift." if b.waiting
                       else "Bonus gifts for this combo have run out."}
                      for b in order.bonuses],
        }


def return_stock(uow, order):
    """An order will not go ahead (cancelled, failed, expired): give its units
    and bonus gifts back, take its units off the gift waitlist, and hand each
    gift that came back to the first unit waiting for that combo (it reaches
    stock only if nobody waits).

    Lock order, as everywhere: the order (the caller locked it), its batches,
    the gift stock rows, then the gift waitlist rows (by id). Nobody locks in
    the other direction: handing out a gift only changes the waiting unit's
    own row, never its order row, so two cancels cannot wait on each other
    in a circle.

    This order's own Bonus rows are read again after the gift stock rows are
    locked: another cancel may have just handed a returned gift to one of
    its waiting units. Using the copy read before the lock would miss that
    gift, and it would vanish instead of going back."""
    combos = {b.combo_id for b in order.bonuses}
    batches = uow.lock_batches(c.batch_id for c in order.claims)
    gifts = uow.load_bonus_stock(combos, lock=True)
    waiting = uow.lock_waiting_bonuses(combos)
    order.bonuses = uow.lock_order_bonuses(order.id)          # read again, under the lock
    domain.give_back(order, batches, gifts)
    domain.leave_gift_waitlist(order)
    others = [b for b in waiting if b.order_id != order.id]
    given = domain.hand_out_returned(order, gifts, others)
    uow.save_stock(batches.values(), gifts.values())
    uow.save_bonuses(order.bonuses + given)
    for bonus in given:
        log("gift_waitlist.gift_given", order_id=bonus.order_id, combo_id=bonus.combo_id)


def restock(uow, combo_id, count):
    """count new gifts for a combo (a staff top-up, or a scheduled release
    coming due), by the combo's rule: to the waiting units first, or clear
    the line and put them all in stock. Locks the gift stock row, then the
    waiting rows, like return_stock. Returns (units given a gift, units
    taken off the line)."""
    stock = uow.load_bonus_stock([combo_id], lock=True)[combo_id]
    waiting = uow.lock_waiting_bonuses([combo_id])
    given, cleared = domain.restock_gifts(stock, count, waiting)
    uow.save_stock([], [stock])
    uow.save_bonuses(given + cleared)
    log("bonus_gifts.restocked", combo_id=combo_id, quantity=count, to_waitlist=len(given),
        waitlist_cleared=bool(cleared))
    return given, cleared


def _places_in_line(uow, orders):
    """{bonus id: units waiting ahead of it} for these orders' waiting units."""
    return uow.waiting_ahead([b.id for o in orders for b in o.bonuses if b.waiting])


def _waitlist_dto(bonus, placed_at, ahead):
    return {"entryId": str(bonus.id), "orderId": bonus.order_id, "comboId": bonus.combo_id,
            "waiting": bonus.waiting, "included": bonus.included,
            "ahead": ahead.get(bonus.id) if bonus.waiting else None, "since": _iso(placed_at)}


def _rule_dto(rule):
    return {"ruleId": str(rule.id), "category": rule.category, "minQty": rule.min_qty,
            "active": rule.active}


def _money(amount):
    return f"{amount:.2f}"


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
