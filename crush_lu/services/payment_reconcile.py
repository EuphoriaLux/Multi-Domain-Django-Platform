"""Re-read Mollie event payments that no webhook has settled.

The abandoned-checkout sweep only re-reads checkouts on seats that are still
``pending`` before the event. A checkout on a seat that changed meanwhile
(member cancelled, waitlisted, event started) is settled only by Mollie's
webhook, which Mollie stops retrying after 10 attempts over 26 hours. This
pass re-reads such rows once they are ``RECONCILE_AFTER`` old, and opens a
``payment_uncertain`` case for one still unsettled after ``UNCERTAIN_AFTER``.

Runs as the second pass of ``release_abandoned_event_checkouts`` (the
``AbandonedCheckoutSweep`` timer, every 10 minutes), inside its own small
budget so the sweep's 60 s timer call is never exceeded.
Design: registration reliability plan, PR 1 (2026-12-21).
"""

import logging
import time as monotonic_clock
from datetime import timedelta

from django.utils import timezone

from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.payments import PaymentTransaction

logger = logging.getLogger(__name__)

RECONCILE_AFTER = timedelta(hours=2)
UNCERTAIN_AFTER = timedelta(hours=24)
# Pay by Bank can stay pending up to 2-3 business days; past this nobody
# re-reads it automatically any more, but its case is still open.
STOP_AFTER = timedelta(days=7)
MAX_PER_RUN = 10
BUDGET_SECONDS = 10


def candidates(now=None):
    now = now or timezone.now()
    return (
        PaymentTransaction.objects.filter(
            provider=PaymentTransaction.Provider.MOLLIE,
            purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
            status=PaymentTransaction.Status.PENDING,
            created_at__lte=now - RECONCILE_AFTER,
            created_at__gte=now - STOP_AFTER,
        ).exclude(mollie_payment_id="")
        # Least recently looked at first, so one stuck row cannot starve the rest.
        .order_by("updated_at", "pk")
    )


def run(*, now=None, budget_seconds=BUDGET_SECONDS, max_rows=MAX_PER_RUN):
    """One bounded pass. Returns outcome counts."""
    from crush_lu.services import mollie
    from crush_lu.services.booking_cases import open_case
    from crush_lu.views_mollie import sync_mollie_payment

    counts = {}
    if not mollie.mollie_configured():
        counts["reconcile_skipped_unconfigured"] = 1
        return counts
    # Old checkouts are read even while new event payments are switched off.
    now = now or timezone.now()
    started = monotonic_clock.monotonic()
    for index, tx in enumerate(candidates(now)[: max_rows * 3]):
        if index >= max_rows or monotonic_clock.monotonic() - started > budget_seconds:
            counts["reconcile_deferred"] = counts.get("reconcile_deferred", 0) + 1
            continue
        try:
            status = sync_mollie_payment(tx)
            outcome = f"reconcile_{status or 'unknown'}"
        except mollie.MollieError as exc:
            logger.warning(
                "[payment_reconcile] could not re-read %s: %s",
                tx.mollie_payment_id,
                exc,
            )
            outcome = "reconcile_error"
        except Exception:  # noqa: BLE001 - one row must not stop the pass
            logger.exception("[payment_reconcile] payment %s failed", tx.pk)
            outcome = "reconcile_error"
        # Touch the row so the next run starts with others.
        PaymentTransaction.objects.filter(
            pk=tx.pk, status=PaymentTransaction.Status.PENDING
        ).update(updated_at=timezone.now())
        tx.refresh_from_db(fields=["status"])
        if (
            tx.status == PaymentTransaction.Status.PENDING
            and tx.created_at <= now - UNCERTAIN_AFTER
        ):
            _case, created = open_case(
                BookingCase.Kind.PAYMENT_UNCERTAIN,
                payment=tx,
                detail=(
                    f"Mollie payment {tx.mollie_payment_id} is still unsettled "
                    f"{(now - tx.created_at).days} day(s) after the checkout "
                    "opened. Check it in the Mollie dashboard."
                ),
            )
            if created:
                counts["uncertain_opened"] = counts.get("uncertain_opened", 0) + 1
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts
