# Domain layer: the menu, release batches, bonus gifts, orders, and every
# business rule about them. This module imports no web framework and no
# database code; it works on plain Python objects that the service layer
# loads and saves.
from datetime import timedelta
from decimal import Decimal

# Order statuses. The life of an order:
#   PENDING_PAYMENT -> PAID      the charge went through
#   PENDING_PAYMENT -> FAILED    declined, or the provider could not be reached
#   PENDING_PAYMENT -> EXPIRED   still unpaid when the payment window closed
#   PENDING_PAYMENT -> CANCELLED the customer cancelled
#   PAID            -> CANCELLED the customer cancelled; the money is refunded
#   CANCELLED / EXPIRED / FAILED that still hold a charge -> REFUNDED
# Then staff take a paid order through the kitchen, one step at a time:
#   PAID -> PREPARING -> READY -> PICKED_UP
PENDING_PAYMENT = "PENDING_PAYMENT"
PAID = "PAID"
FAILED = "FAILED"
EXPIRED = "EXPIRED"
CANCELLED = "CANCELLED"
REFUNDED = "REFUNDED"
PREPARING = "PREPARING"
READY = "READY"
PICKED_UP = "PICKED_UP"
ENDED_UNPAID = (CANCELLED, EXPIRED, FAILED)   # the order will not go ahead
NEXT_PICKUP_STEP = {PAID: PREPARING, PREPARING: READY, READY: PICKED_UP}
IN_PROGRESS = tuple(NEXT_PICKUP_STEP)         # paid and not picked up yet: on the staff queue

# Outbox entries: calls to the payment provider that we owe.
CHARGE = "CHARGE"
REFUND = "REFUND"
OUTBOX_PENDING = "PENDING"      # still to be sent (maybe after a failed try)
OUTBOX_DONE = "DONE"
OUTBOX_FAILED = "FAILED"        # given up; the order was dealt with
OUTBOX_SKIPPED = "SKIPPED"      # a charge not sent: the order ended first
CURRENCY = "CAD"
PAYMENT_WINDOW = timedelta(minutes=15)    # how long the customer has to pay
PREP_TIME = timedelta(minutes=15)         # from placing an order to ready for pickup

# Waitlist entries. The life of an entry:
#   WAITING -> OFFERED   a unit came back and is held for this person
#   OFFERED -> CLAIMED   they ordered it
#   OFFERED -> LAPSED    they did not order it in time; it goes to the next person
#   WAITING / OFFERED -> LEFT   they left the waitlist
WAITING = "WAITING"
OFFERED = "OFFERED"
CLAIMED = "CLAIMED"
LAPSED = "LAPSED"
LEFT = "LEFT"
OFFER_WINDOW = timedelta(minutes=10)      # how long a unit is held for the first in line


# ---------- errors: each rule violation has a stable, machine-readable code ----------

class DomainError(Exception):
    code = "DOMAIN_ERROR"
    message = "A business rule was violated."

    def __init__(self, **details):
        super().__init__(self.message)
        self.details = details


class UnknownItem(DomainError):
    code = "UNKNOWN_ITEM"
    message = "The order refers to an item that is not on the menu."


class PerOrderLimit(DomainError):
    code = "PER_ORDER_LIMIT"
    message = "The order asks for more units of an item than one order may take."


class SoldOut(DomainError):
    code = "SOLD_OUT"
    message = "Not enough units of an item are on sale right now."


class OrderNotFound(DomainError):
    code = "ORDER_NOT_FOUND"
    message = "No such order."


class ItemNotFound(DomainError):
    code = "ITEM_NOT_FOUND"
    message = "No such item."


class OrderNotCancellable(DomainError):
    code = "ORDER_NOT_CANCELLABLE"
    message = "Only an order that is awaiting payment or paid can be cancelled."


class OrderNotAdvanceable(DomainError):
    code = "ORDER_NOT_ADVANCEABLE"
    message = "This order has no next pickup step (it is not paid, or already picked up)."


class BatchNotAllowed(DomainError):
    code = "BATCH_NOT_ALLOWED"
    message = "Release batches can only be added to limited single items."


class UsernameTaken(DomainError):
    code = "USERNAME_TAKEN"
    message = "This username is already taken."


class InvalidItem(DomainError):
    code = "INVALID_ITEM"
    message = "The new menu item breaks a menu rule (see details.reason)."


class ItemIdTaken(DomainError):
    code = "ITEM_ID_TAKEN"
    message = "An item with this id already exists."


class NotACombo(DomainError):
    code = "NOT_A_COMBO"
    message = "Bonus gifts belong to combos; this item is not a combo."


class WaitlistNotAllowed(DomainError):
    code = "WAITLIST_NOT_ALLOWED"
    message = "Only limited single items have a waitlist."


class ItemNotSoldOut(DomainError):
    code = "ITEM_NOT_SOLD_OUT"
    message = "This item is still on sale; order it instead."


class AlreadyOnWaitlist(DomainError):
    code = "ALREADY_ON_WAITLIST"
    message = "You are already on the waitlist for this item."


class WaitlistEntryNotFound(DomainError):
    code = "WAITLIST_ENTRY_NOT_FOUND"
    message = "No such waitlist entry."


class OfferNotAvailable(DomainError):
    code = "OFFER_NOT_AVAILABLE"
    message = "No unit is held for this waitlist entry (not yet, or no longer)."


class WaitlistEntryClosed(DomainError):
    code = "WAITLIST_ENTRY_CLOSED"
    message = "This waitlist entry has already been used or has lapsed."


class OrderRuleViolation(DomainError):
    code = "ORDER_RULE_VIOLATION"
    message = "The order breaks one of the shop's order rules."

    def __init__(self, category, min_qty, counted):
        super().__init__(category=category, minQty=min_qty, counted=counted)
        noun = {"drink": "drink", "food": "food item", "other": "other item"}[category]
        self.message = f"Each order needs at least {min_qty} {noun}{'s' if min_qty > 1 else ''}."


class OrderRuleNotFound(DomainError):
    code = "ORDER_RULE_NOT_FOUND"
    message = "No such order rule."


class InvalidChoice(DomainError):
    code = "INVALID_CHOICE"
    message = "A choice on an order line is not offered for that item (see details)."


class InvalidTransition(DomainError):
    code = "INVALID_TRANSITION"
    message = "The order cannot make this status change."


# ---------- accounts ----------

def new_customer(user_id, username, password_hash):
    """Anyone may sign up, but only as a customer: staff accounts are
    created by the shop, never through registration."""
    return {"id": user_id, "username": username,
            "password_hash": password_hash, "role": "customer"}


# ---------- the objects ----------

class Item:
    def __init__(self, id, name, kind, price, limited, per_order_limit, components=None,
                 choices=None, category="other"):
        self.id, self.name, self.kind = id, name, kind
        self.price = Decimal(price)
        self.limited = limited                     # sold only from release batches?
        self.per_order_limit = per_order_limit     # None = no limit
        self.components = components or {}         # combo only: item_id -> qty
        # Combo only: slot -> the items allowed there, the default first.
        # The default is the component in self.components.
        self.choices = choices or {}
        self.category = category                   # food, drink or other

    @property
    def is_combo(self):
        return self.kind == "combo"

    def parts(self, chosen=None):
        """The single items one unit of this menu entry is made of:
        {item_id: qty}. For a combo, each chosen item replaces the default of
        its slot; a slot that is not chosen keeps its default, so a line
        without choices means exactly what it did before choices existed."""
        chosen = chosen or {}
        if not self.is_combo:
            if chosen:
                raise InvalidChoice(itemId=self.id, choices=chosen)
            return {self.id: 1}
        parts = dict(self.components)
        for slot, pick in chosen.items():
            allowed = self.choices.get(slot)
            if allowed is None or pick not in allowed:
                raise InvalidChoice(itemId=self.id, slot=slot, choice=pick)
            default = allowed[0]
            qty = parts.pop(default)
            parts[pick] = parts.get(pick, 0) + qty
        return parts

    def options_for(self, part_id):
        """The items that may stand in for this component: its slot's
        allowed items, or just itself when it has no slot."""
        for allowed in self.choices.values():
            if allowed[0] == part_id:
                return allowed
        return [part_id]


class Batch:
    """Units of one limited item released at one time (contended resource 1)."""
    def __init__(self, id, item_id, release_at, quantity, remaining):
        self.id, self.item_id, self.release_at = id, item_id, release_at
        self.quantity, self.remaining = quantity, remaining


class BonusStock:
    """Bonus gifts left for one combo (contended resource 2)."""
    def __init__(self, combo_id, remaining):
        self.combo_id, self.remaining = combo_id, remaining


class BonusRelease:
    """Bonus gifts for a combo that staff scheduled for later: at release_at
    the worker adds quantity to the combo's gift count (released_at = when)."""
    def __init__(self, id, combo_id, release_at, quantity, released_at=None):
        self.id, self.combo_id = id, combo_id
        self.release_at, self.quantity, self.released_at = release_at, quantity, released_at


class OrderLine:
    def __init__(self, item_id, qty, unit_price, choices=None):
        self.item_id, self.qty, self.unit_price = item_id, qty, unit_price
        self.choices = choices or None             # e.g. {"drink": "drink-lemonade"}


class Claim:
    """qty units of item_id taken from batch_id; a cancel puts them back there."""
    def __init__(self, batch_id, item_id, qty):
        self.batch_id, self.item_id, self.qty = batch_id, item_id, qty


class Bonus:
    """One combo unit in an order, and whether it came with a bonus gift."""
    def __init__(self, combo_id, included):
        self.combo_id, self.included = combo_id, included


class Order:
    def __init__(self, id, user_id, status, total, currency, payment_due_by,
                 created_at, lines, claims, bonuses, charge_id=None, needs_attention=False,
                 ready_estimate=None):
        self.id, self.user_id, self.status = id, user_id, status
        self.total, self.currency = total, currency
        self.payment_due_by, self.created_at = payment_due_by, created_at
        self.lines, self.claims, self.bonuses = lines, claims, bonuses
        self.charge_id = charge_id                  # the provider's id, once charged
        self.needs_attention = needs_attention      # a person has to refund by hand
        self.ready_estimate = ready_estimate        # when it should be ready for pickup

    @property
    def may_be_charged(self):
        """Only an order still awaiting payment may be charged. Once it has
        expired or been cancelled, no new charge is sent for it."""
        return self.status == PENDING_PAYMENT

    @property
    def owes_refund(self):
        """Money was taken but the order will not go ahead: pay it back."""
        return self.charge_id is not None and self.status in ENDED_UNPAID

    def cancel(self):
        """Move the order to CANCELLED. Returns True when its units and bonus
        gifts must be given back, False when it was already cancelled
        (cancelling twice is not an error, and gives nothing back twice).
        A paid order can be cancelled too; owes_refund is then True. Once
        the kitchen has started (PREPARING or later) it cannot."""
        if self.status == CANCELLED:
            return False
        if self.status not in (PENDING_PAYMENT, PAID):
            raise OrderNotCancellable(orderId=self.id, status=self.status)
        self.status = CANCELLED
        return True

    def advance(self):
        """Staff move a paid order one pickup step on:
        PAID -> PREPARING -> READY -> PICKED_UP. No skipping, no going back."""
        next_status = NEXT_PICKUP_STEP.get(self.status)
        if next_status is None:
            raise OrderNotAdvanceable(orderId=self.id, status=self.status)
        self.status = next_status

    def mark_paid(self, charge_id):
        """The provider took the money. A waiting order becomes PAID. If the
        order was cancelled, expired or failed in the meantime, the charge is
        only recorded, and owes_refund tells the caller to pay it back."""
        if self.charge_id is not None:
            # One charge per order: a second one would mean charging twice.
            raise InvalidTransition(orderId=self.id, status=self.status)
        if self.status == PENDING_PAYMENT:
            self.status = PAID
        self.charge_id = charge_id

    def mark_failed(self):
        """The charge was declined or could not be made. Returns True when the
        units and gifts must be given back, False when the order had already
        ended (cancelled or expired) and gave them back then."""
        if self.status in (CANCELLED, EXPIRED):
            return False
        if self.status != PENDING_PAYMENT:
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.status = FAILED
        return True

    def is_overdue(self, now):
        return self.status == PENDING_PAYMENT and now >= self.payment_due_by

    def expire(self, now):
        """The payment window closed before any charge went through. The
        caller gives the units and gifts back."""
        if not self.is_overdue(now):
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.status = EXPIRED

    def mark_refunded(self):
        if not self.owes_refund:
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.status = REFUNDED

    def flag_for_attention(self):
        """Automatic handling has run out for an order that will not go
        ahead: its refund keeps failing, or we never found out whether it
        was charged. A person checks with the provider and pays the
        customer back if needed (the order stays as it is, flagged)."""
        if self.status not in ENDED_UNPAID:
            raise InvalidTransition(orderId=self.id, status=self.status)
        self.needs_attention = True


class OutboxEntry:
    """A call to the payment provider that we owe. It is saved in the same
    transaction as the change it follows from, and a worker sends it later,
    retrying until it is done."""
    def __init__(self, id, order_id, kind, payload, correlation_id,
                 status=OUTBOX_PENDING, attempts=0, next_attempt_at=None, last_error=None):
        self.id, self.order_id, self.kind = id, order_id, kind
        self.payload = payload                       # amount, currency, chargeId
        self.correlation_id = correlation_id         # the request that caused it
        self.status = status
        self.attempts = attempts                     # failed tries so far
        self.next_attempt_at = next_attempt_at       # None = as soon as possible
        self.last_error = last_error

    def give_up_charging(self, declined):
        """The worker stops trying to charge. Returns True when the entry
        must stay open to look the charge up later.
        Declined: the provider said no, so no money moved; the entry is done
        (FAILED). Otherwise (timeouts, provider unreachable) we do not know
        whether an earlier try charged the customer: the entry stays PENDING
        with its tries counted from zero. The order has ended by then, so
        from now on it is only looked up, never charged again."""
        if declined:
            self.status = OUTBOX_FAILED
            return False
        self.attempts = 0
        return True

    @property
    def idempotency_key(self):
        """Derived from the order, so every retry sends the SAME key and the
        provider charges (or refunds) at most once."""
        return f"{self.kind.lower()}-{self.order_id}"


def charge_for(order, correlation_id):
    return OutboxEntry(None, order.id, CHARGE,
                       {"amount": f"{order.total:.2f}", "currency": order.currency},
                       correlation_id)


def refund_for(order, correlation_id):
    return OutboxEntry(None, order.id, REFUND,
                       {"chargeId": order.charge_id, "amount": f"{order.total:.2f}",
                        "currency": order.currency},
                       correlation_id)


class WaitlistEntry:
    """One customer waiting for one unit of a sold-out limited item."""
    def __init__(self, id, item_id, user_id, status, created_at,
                 batch_id=None, offer_expires_at=None):
        self.id, self.item_id, self.user_id = id, item_id, user_id
        self.status, self.created_at = status, created_at
        self.batch_id = batch_id                   # where the held unit belongs
        self.offer_expires_at = offer_expires_at   # held for them until then

    def offer(self, batch_id, now):
        """A unit of this item came back: hold it for this person."""
        if self.status != WAITING:
            raise InvalidTransition(entryId=self.id, status=self.status)
        self.status, self.batch_id = OFFERED, batch_id
        self.offer_expires_at = now + OFFER_WINDOW

    def offer_lapsed(self, now):
        return self.status == OFFERED and now >= self.offer_expires_at

    def lapse(self, now):
        """The hold ran out before they ordered."""
        if not self.offer_lapsed(now):
            raise InvalidTransition(entryId=self.id, status=self.status)
        self.status = LAPSED

    def leave(self):
        """They leave the waitlist. Returns True when they were holding a
        unit that must now go to someone else. Leaving twice changes nothing."""
        if self.status == LEFT:
            return False
        if self.status not in (WAITING, OFFERED):
            raise WaitlistEntryClosed(entryId=self.id, status=self.status)
        holding = self.status == OFFERED
        self.status = LEFT
        return holding

    def claim(self, now):
        """They order the unit held for them, before the hold runs out."""
        if self.status != OFFERED or now >= self.offer_expires_at:
            raise OfferNotAvailable(entryId=self.id, status=self.status)
        self.status = CLAIMED


def join_waitlist(item, units_on_sale, user_id, now):
    """Anyone may wait for a limited single item, but only while it is sold
    out (otherwise they can simply order it). A combo is sold out because one
    of its items is: wait for that item."""
    if item.is_combo or not item.limited:
        raise WaitlistNotAllowed(itemId=item.id)
    if units_on_sale > 0:
        raise ItemNotSoldOut(itemId=item.id, available=units_on_sale)
    return WaitlistEntry(None, item.id, user_id, WAITING, now)


def offer_returned_units(order, batches, waitlist, now):
    """Called right after give_back(), in the same transaction: each unit of
    a limited item that came back goes straight to the first person waiting
    for it, so it never shows as on sale and nobody else can take it.
    Its batch gives the unit up again (remaining - 1); the entry holds it.
    waitlist: the entries for these items, oldest first.
    Returns the entries that got a unit."""
    offered = []
    for claim in order.claims:
        for _ in range(claim.qty):
            entry = first_waiting(waitlist, claim.item_id)
            if entry is None:
                break                              # nobody waiting: the unit stays on sale
            batches[claim.batch_id].remaining -= 1
            entry.offer(claim.batch_id, now)
            offered.append(entry)
    return offered


def pass_on(batch, item_id, waitlist, now):
    """A held unit was given up (the offer lapsed, or its holder left). The
    next person waiting gets it; if nobody is waiting it goes back on sale.
    Returns the entry that got it, or None."""
    entry = first_waiting(waitlist, item_id)
    if entry is None:
        batch.remaining += 1
        return None
    entry.offer(batch.id, now)
    return entry


def first_waiting(waitlist, item_id):
    return next((e for e in waitlist if e.item_id == item_id and e.status == WAITING), None)


def order_for_offer(entry, order_id, item, now):
    """The holder of an offer orders it: an order for that one unit, taken
    from the unit held for them (no batch changes), paid like any order."""
    entry.claim(now)
    return Order(order_id, entry.user_id, PENDING_PAYMENT, item.price, CURRENCY,
                 now + PAYMENT_WINDOW, now, [OrderLine(item.id, 1, item.price)],
                 [Claim(entry.batch_id, item.id, 1)], [],
                 ready_estimate=ready_estimate(now))


# ---------- rules for placing an order ----------

def units_needed(wanted, items):
    """Turn the order lines into single-item unit counts. A combo is
    expanded into its components (with the customer's choices), so a Hero
    Set and a Hero Burger both count against the same burger stock.
    wanted: list of (item_id, qty) or (item_id, qty, choices).
    Returns {single item_id: qty}."""
    units = {}
    for item_id, qty, *chosen in wanted:
        item = items.get(item_id)
        if item is None:
            raise UnknownItem(itemId=item_id)
        for part_id, part_qty in item.parts(chosen[0] if chosen else None).items():
            units[part_id] = units.get(part_id, 0) + part_qty * qty
    return units


CATEGORIES = ("food", "drink", "other")


class OrderRule:
    """A shop rule: every order needs at least min_qty units of a category."""
    def __init__(self, id, category, min_qty, active=True):
        self.id, self.category, self.min_qty, self.active = id, category, min_qty, active


def check_order_rules(units, items, rules):
    """Every active rule must hold. Units are counted after combos are
    expanded, so the soda inside a Hero Set counts as a drink."""
    for rule in rules:
        if not rule.active:
            continue
        counted = sum(qty for item_id, qty in units.items()
                      if items[item_id].category == rule.category)
        if counted < rule.min_qty:
            raise OrderRuleViolation(rule.category, rule.min_qty, counted)


def check_per_order_limits(units, items):
    """An item's per-order limit counts every unit of it in the order,
    whether ordered alone or inside a combo."""
    for item_id, qty in sorted(units.items()):
        limit = items[item_id].per_order_limit
        if limit is not None and qty > limit:
            raise PerOrderLimit(itemId=item_id, limit=limit, requested=qty)


def units_left(item_id, batches):
    """Units of an item still on sale: the sum over its released batches."""
    return sum(b.remaining for b in batches if b.item_id == item_id)


def place_order(order_id, user_id, wanted, units, items, batches, bonus_stock, now):
    """Build the order and take its units and bonus gifts.
    batches: the released batches of the ordered limited items, earliest first.
    bonus_stock: {combo_id: BonusStock} for the ordered combos.
    Changes batches and bonus_stock in place; the caller saves them."""
    # 1. Check every limited item before taking anything, so a sold-out
    #    item leaves all stock untouched.
    for item_id, qty in sorted(units.items()):
        if items[item_id].limited and units_left(item_id, batches) < qty:
            raise SoldOut(itemId=item_id, requested=qty,
                          available=units_left(item_id, batches))

    # 2. Take units, starting with the earliest released batch.
    claims = []
    for item_id, qty in sorted(units.items()):
        if items[item_id].limited:
            claims += _take_from_batches(item_id, qty, batches)

    # 3. Each combo unit gets a bonus gift if one is left. Running out of
    #    gifts never blocks the order; it is recorded as included=False.
    bonuses = []
    for item_id, qty, *_ in wanted:
        if items[item_id].is_combo:
            for _ in range(qty):
                stock = bonus_stock.get(item_id)
                included = stock is not None and stock.remaining > 0
                if included:
                    stock.remaining -= 1
                bonuses.append(Bonus(item_id, included))

    # 4. Price the order.
    lines = [OrderLine(item_id, qty, items[item_id].price, chosen[0] if chosen else None)
             for item_id, qty, *chosen in wanted]
    total = sum((line.unit_price * line.qty for line in lines), Decimal("0.00"))

    return Order(order_id, user_id, PENDING_PAYMENT, total, CURRENCY,
                 now + PAYMENT_WINDOW, now, lines, claims, bonuses,
                 ready_estimate=ready_estimate(now))


def ready_estimate(placed_at):
    """When an order placed at this time should be ready for pickup."""
    return placed_at + PREP_TIME


def _take_from_batches(item_id, qty, batches):
    claims = []
    for batch in batches:
        if qty == 0:
            break
        if batch.item_id != item_id or batch.remaining == 0:
            continue
        taken = min(qty, batch.remaining)
        batch.remaining -= taken
        qty -= taken
        claims.append(Claim(batch.id, item_id, taken))
    return claims


# ---------- giving stock back (compensation) ----------

def give_back(order, batches, bonus_stock):
    """Return the units of an order that will not go ahead (cancelled,
    failed or expired) to the batches they came from, and its bonus gifts
    to the combo's count.
    batches: {batch_id: Batch}; bonus_stock: {combo_id: BonusStock}."""
    for claim in order.claims:
        batches[claim.batch_id].remaining += claim.qty
    for bonus in order.bonuses:
        if bonus.included:
            bonus_stock[bonus.combo_id].remaining += 1


# ---------- rules for the menu and for staff ----------

def available(item, items, batches):
    """How many of this menu entry can be ordered now; None = unlimited.
    A combo is limited by its scarcest component; a component with a choice
    counts its best-stocked option (an unlimited option never limits)."""
    if not item.is_combo:
        return units_left(item.id, batches) if item.limited else None
    counts = []
    for part_id, qty in item.components.items():
        options = item.options_for(part_id)
        if all(items[o].limited for o in options):
            counts.append(max(units_left(o, batches) for o in options) // qty)
    return min(counts) if counts else None


def next_release(item, upcoming, gift_releases):
    """When more of this menu entry comes; None if nothing is scheduled.
    A single item: its earliest batch not on sale yet (upcoming).
    A combo: its next bonus gift release, never its items' batches, so a
    combo never suggests that its gifts come back with the next burgers."""
    if item.is_combo:
        release = next_bonus_release(item, gift_releases)
        return release.release_at if release else None
    times = [b.release_at for b in upcoming if b.item_id == item.id]
    return min(times) if times else None


def next_bonus_release(combo, gift_releases):
    """The combo's earliest bonus gift release not made yet, or None."""
    mine = [r for r in gift_releases if r.combo_id == combo.id and r.released_at is None]
    return min(mine, key=lambda r: r.release_at) if mine else None


def schedule_bonus_gifts(combo, quantity, release_at, now):
    """Staff add gifts to a combo: now (returns None: add them at once), or
    at a later time (returns the BonusRelease to save). A time in the past
    means now."""
    check_takes_bonus_gifts(combo)
    if release_at is None or release_at <= now:
        return None
    return BonusRelease(None, combo.id, release_at, quantity)


def new_batch(batch_id, item, release_at, quantity):
    """Staff schedule a release batch. Only limited single items are sold
    from batches; a combo always draws on its components' batches."""
    if item.is_combo or not item.limited:
        raise BatchNotAllowed(itemId=item.id)
    return Batch(batch_id, item.id, release_at, quantity, quantity)


def new_menu_item(item_id, name, kind, price, limited, per_order_limit,
                  components, bonus_gifts, items, category="other"):
    """Staff add a single item or a combo to the menu.
    components: [(item_id, qty)] for a combo; items: the current menu.
    Returns (Item, BonusStock or None). A combo always gets a gift row,
    even with 0 gifts, so gifts can be added to it later."""
    if Decimal(price) <= 0:
        raise InvalidItem(itemId=item_id, reason="The price must be greater than 0.")

    if kind == "single":
        if components or bonus_gifts is not None:
            raise InvalidItem(itemId=item_id,
                              reason="A single item has no components and no bonus gifts.")
        # A new limited item has no batches yet, so it shows as sold out
        # until staff add one.
        return Item(item_id, name, "single", price, bool(limited), per_order_limit,
                    category=category), None

    # A combo has no stock or limit of its own: both come from its components.
    if limited is not None or per_order_limit is not None:
        raise InvalidItem(itemId=item_id, reason="A combo takes its stock and per-order "
                                                 "limits from its components.")
    if not components:
        raise InvalidItem(itemId=item_id, reason="A combo needs at least one component.")
    part_ids = [part_id for part_id, _ in components]
    if len(set(part_ids)) != len(part_ids):
        raise InvalidItem(itemId=item_id, reason="Each component may appear only once; "
                                                 "use qty for more than one.")
    for part_id in part_ids:
        part = items.get(part_id)
        if part is None or part.is_combo:
            raise InvalidItem(itemId=item_id, component=part_id,
                              reason="Components must be existing single items "
                                     "(a combo cannot contain a combo).")
    combo = Item(item_id, name, "combo", price, False, None, dict(components),
                 category=category)
    return combo, BonusStock(item_id, bonus_gifts or 0)


def check_takes_bonus_gifts(item):
    """Only combos come with bonus gifts."""
    if not item.is_combo:
        raise NotACombo(itemId=item.id)
