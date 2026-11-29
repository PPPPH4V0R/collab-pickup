# The payment worker: a separate process that does what the outbox says
# we owe the payment provider (charges and refunds), and expires orders
# whose payment window has closed.
#
# Delivery is at-least-once: an entry is retried until it is done, and
# every retry sends the same idempotency key, so the provider charges or
# refunds at most once. Each result (order status, outbox status, stock
# given back, a refund queued) commits in ONE transaction. The call to the
# provider happens outside any transaction.
#
# Run: python -m app.worker
import random
import time
from datetime import datetime, timedelta, timezone
from app import domain
from app.config import settings
from app.logs import correlation_id, log
from app.payment import PaymentClient, PaymentDeclined, PaymentTimeout, PaymentUnavailable
from app.postgres_repository import PostgresRepository, make_engine
from app.service import lock_for_hold, pass_on_hold, return_stock

MAX_ATTEMPTS = 5                     # after the 5th failed try we give up
LEASE = timedelta(seconds=60)        # a claimed entry is ours for this long
BATCH = 5                            # entries claimed per round
POLL_SECONDS = 1


def backoff(attempts, rng=random.random):
    """Exponential backoff with jitter: the base wait is 1, 2, 4, 8 s after
    the 1st, 2nd, 3rd, 4th failure, times a random factor from 0.5 to 1.5.
    Why the jitter: when many orders fail at once (the provider went down),
    fixed waits would make them all retry in the same second and hit the
    provider together just as it recovers; random waits spread them out.
    rng returns a number in [0, 1); tests pass a fixed one."""
    base = 2 ** (attempts - 1)
    return timedelta(seconds=base * (0.5 + rng()))


def utc_now():
    return datetime.now(timezone.utc)


class Worker:
    def __init__(self, repo, payment, clock=utc_now, rng=random.random):
        self.repo, self.payment, self.clock = repo, payment, clock
        self.rng = rng                       # the jitter's random numbers

    def run_once(self):
        """One round: expire overdue orders and waitlist holds, then send the
        entries that are due."""
        self.expire_overdue()
        self.lapse_offers()
        self.release_bonus_gifts()
        with self.repo.unit_of_work() as uow:
            entries = uow.claim_outbox(self.clock(), LEASE, BATCH)
        for entry in entries:
            self.process(entry)

    def process(self, entry):
        # Log under the id of the request that placed (or cancelled) the order.
        correlation_id.set(entry.correlation_id)
        try:
            if entry.kind == domain.CHARGE:
                self._charge(entry)
            else:
                self._refund(entry)
        except PaymentUnavailable as err:
            self._failed_try(entry, str(err))

    # ---------- charges ----------

    def _charge(self, entry):
        key, pay = entry.idempotency_key, entry.payload
        with self.repo.unit_of_work() as uow:
            order = uow.find_order(entry.order_id)
        if not order.may_be_charged:
            self._charge_for_ended_order(entry)
            return
        try:
            charge_id = self.payment.charge(key, pay["amount"], pay["currency"],
                                            entry.correlation_id)
        except PaymentDeclined:
            log("charge.declined", order_id=entry.order_id)
            self._charge_failed(entry, "declined", declined=True)
            return
        except PaymentTimeout:
            # No answer in time: the charge may or may not have happened.
            # Ask the provider instead of guessing.
            log("charge.timeout", level="warning", order_id=entry.order_id)
            charge_id = self.payment.find_charge(key, entry.correlation_id)
            if charge_id is None:
                raise              # not made: retry later, with the same key
        self._charged(entry, charge_id)

    def _charge_for_ended_order(self, entry):
        """The order expired, was cancelled, or failed without an answer
        before we could charge it. Send no new charge; only ask whether an
        earlier try (one that timed out) went through. If it did, record it,
        which queues a refund."""
        charge_id = self.payment.find_charge(entry.idempotency_key, entry.correlation_id)
        if charge_id is not None:
            self._charged(entry, charge_id)
            return
        with self.repo.unit_of_work() as uow:
            entry.status = domain.OUTBOX_SKIPPED
            uow.save_outbox(entry)
        log("charge.skipped", order_id=entry.order_id, reason="order ended before payment")

    def _charged(self, entry, charge_id):
        with self.repo.unit_of_work() as uow:
            order = uow.lock_order(entry.order_id)
            order.mark_paid(charge_id)
            if order.owes_refund:
                # The order ended while the money was being taken: pay it back.
                uow.add_outbox(domain.refund_for(order, entry.correlation_id))
            uow.save_order(order)
            entry.status = domain.OUTBOX_DONE
            uow.save_outbox(entry)
        log("charge.succeeded", order_id=order.id, charge_id=charge_id,
            order_status=order.status, refund_queued=order.owes_refund)

    def _charge_failed(self, entry, reason, declined):
        """Declined, or still failing after the last try: the order fails and
        its units and gifts go back (unless it had already ended and given
        them back), so nobody waits for it. Unless it was declined, the entry
        stays open to find out later whether the customer was charged."""
        with self.repo.unit_of_work() as uow:
            order = uow.lock_order(entry.order_id)
            if order.mark_failed():
                return_stock(uow, order, self.clock())
            uow.save_order(order)
            check_later = entry.give_up_charging(declined)
            if check_later:
                entry.next_attempt_at = self.clock() + backoff(1, self.rng)
            entry.last_error = reason
            uow.save_outbox(entry)
        log("charge.failed", level="warning", order_id=order.id, reason=reason,
            order_status=order.status, will_check_charge=check_later)

    # ---------- refunds ----------

    def _refund(self, entry):
        pay = entry.payload
        refund_id = self.payment.refund(entry.idempotency_key, pay["chargeId"], pay["amount"],
                                        pay["currency"], entry.correlation_id)
        with self.repo.unit_of_work() as uow:
            order = uow.lock_order(entry.order_id)
            order.mark_refunded()
            uow.save_order(order)
            entry.status = domain.OUTBOX_DONE
            uow.save_outbox(entry)
        log("refund.succeeded", order_id=order.id, refund_id=refund_id)

    # ---------- the human step ----------

    def _hand_to_staff(self, entry, reason):
        """Automatic handling is exhausted: the refund keeps failing, or we
        cannot even find out whether the customer was charged. Flag the
        order so staff see it, check with the provider and pay the customer
        back by hand."""
        with self.repo.unit_of_work() as uow:
            order = uow.lock_order(entry.order_id)
            order.flag_for_attention()
            uow.save_order(order)
            entry.status, entry.last_error = domain.OUTBOX_FAILED, reason
            uow.save_outbox(entry)
        log("handed_to_staff", level="error", order_id=order.id, kind=entry.kind,
            reason=reason, needs_attention=True)

    # ---------- retries ----------

    def _failed_try(self, entry, error):
        entry.attempts += 1
        if entry.attempts >= MAX_ATTEMPTS:
            self._give_up(entry, f"gave up after {entry.attempts} tries: {error}")
            return
        wait = backoff(entry.attempts, self.rng)
        entry.next_attempt_at = self.clock() + wait
        entry.last_error = error
        with self.repo.unit_of_work() as uow:
            uow.save_outbox(entry)
        log("retry.scheduled", level="warning", order_id=entry.order_id, kind=entry.kind,
            attempt=entry.attempts, retry_in_s=round(wait.total_seconds(), 1), error=error)

    def _give_up(self, entry, reason):
        """Out of tries. A charge for an order still awaiting payment fails
        the order (and keeps checking for the money); a lookup for an ended
        order, or a refund, goes to staff."""
        if entry.kind == domain.CHARGE:
            with self.repo.unit_of_work() as uow:
                order = uow.find_order(entry.order_id)
            if order.may_be_charged:
                self._charge_failed(entry, reason, declined=False)
                return
        self._hand_to_staff(entry, reason)

    # ---------- expiry ----------

    def expire_overdue(self):
        """Orders still unpaid after their payment window expire, and their
        units and gifts go back. Each order in its own transaction, locked
        first, so a payment or a cancel happening right now wins or waits."""
        correlation_id.set(None)
        now = self.clock()
        with self.repo.unit_of_work() as uow:
            order_ids = uow.overdue_order_ids(now)
        for order_id in order_ids:
            with self.repo.unit_of_work() as uow:
                order = uow.lock_order(order_id)
                if not order.is_overdue(now):        # paid or cancelled meanwhile
                    continue
                order.expire(now)
                return_stock(uow, order, self.clock())
                uow.save_order(order)
            log("order.expired", order_id=order_id)


    def lapse_offers(self):
        """Units held on the waitlist for too long go to the next person
        waiting, or back on sale. One entry per transaction, locked in the
        usual order (batches, then the waitlist)."""
        correlation_id.set(None)
        now = self.clock()
        with self.repo.unit_of_work() as uow:
            entry_ids = uow.lapsed_offer_ids(now)
        for entry_id in entry_ids:
            with self.repo.unit_of_work() as uow:
                entry, batches, waitlist = lock_for_hold(uow, entry_id)
                if not entry.offer_lapsed(now):          # claimed or left meanwhile
                    continue
                entry.lapse(now)
                pass_on_hold(uow, entry, batches, waitlist, now)
                uow.save_waitlist_entry(entry)
            log("waitlist.lapsed", entry_id=entry_id, item_id=entry.item_id)


    def release_bonus_gifts(self):
        """Scheduled bonus gifts whose time has come are added to their
        combo's count, each release in its own transaction and exactly once.
        If the worker is late, the gifts only appear later; never twice."""
        correlation_id.set(None)
        now = self.clock()
        with self.repo.unit_of_work() as uow:
            release_ids = uow.due_bonus_release_ids(now)
        for release_id in release_ids:
            with self.repo.unit_of_work() as uow:
                release = uow.release_bonus_gifts(release_id, now)
            if release is not None:
                log("bonus_gifts.released", combo_id=release.combo_id, quantity=release.quantity)


def main():
    worker = Worker(PostgresRepository(make_engine(settings.database_url)),
                    PaymentClient(settings.payment_url))
    log("worker.started", payment_url=settings.payment_url)
    while True:
        try:
            worker.run_once()
        except Exception as err:
            # Keep running: a claimed entry is simply due again after its lease.
            log("worker.error", level="error", error=repr(err))
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
