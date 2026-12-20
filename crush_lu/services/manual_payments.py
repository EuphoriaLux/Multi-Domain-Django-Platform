"""Record a cash payment taken at the door for one event seat.

Used by the coach "Mark paid (cash)" button (``views_coach.coach_mark_paid_cash``).
It is the door-shaped slice of what ``EventRegistrationAdmin.save_model`` does
when staff tick ``payment_confirmed``, kept in the same order and with the same
guards, but only for the case a coach meets at the door: an unpaid seat holder
(``pending``, ``confirmed`` or already ``attended``) on a paid, non-cancelled
event. Cancelled rows and cancelled events stay with the admin, whose branches
for them settle credits and resale in ways a door button must not trigger.

Order, as in the admin and the checkout callback:
PaymentTransaction -> MeetupEvent -> curated group state -> EventRegistration.
"""

import logging
import uuid
from functools import partial

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from crush_lu.models.events import EventRegistration, MeetupEvent
from crush_lu.models.payments import EventCheckoutCreationClaim, PaymentTransaction
from crush_lu.services import mollie
from crush_lu.services.sumup import SumUpClient

logger = logging.getLogger(__name__)

# Statuses a coach may record door cash for: the seat is held, and an
# attendee is often scanned in before the cash is counted.
CASH_PAYABLE_STATUSES = ("pending", "confirmed", "attended")


class CashPaymentRefused(Exception):
    """The payment was not recorded; ``str(exc)`` is the coach-facing reason."""


def cash_payment_refusal(registration, event):
    """Why door cash cannot be recorded for this row, or None if it can."""
    if event.is_cancelled:
        return _("This event is cancelled.")
    if event.registration_fee <= 0:
        return _("This event is free; there is nothing to pay.")
    if registration.payment_confirmed:
        return _("This registration is already paid.")
    if registration.status not in CASH_PAYABLE_STATUSES:
        return _("Payment can only be recorded for someone holding a seat.")
    return None


def _seat_payments(registration_id):
    return PaymentTransaction.objects.filter(
        event_registration_id=registration_id,
        purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
    )


def _pending_checkouts(registration_id):
    # Mollie inserts a row BEFORE asking for a link. An empty id can mean
    # another request is about to publish a payable checkout.
    return _seat_payments(registration_id).filter(
        Q(provider=PaymentTransaction.Provider.MOLLIE) | ~Q(sumup_checkout_id=""),
        status=PaymentTransaction.Status.PENDING,
    )


def _close_mollie_for_cash(payment_id):
    """Only retire an untouched checkout. Never interrupt a payment in flight."""
    if not payment_id:
        return False
    try:
        client = mollie.MollieClient()
        remote = client.get_payment(payment_id)
        if remote.get("id") != payment_id:
            return False
        if remote.get("status") == "open" and remote.get("isCancelable") is not False:
            remote = client.cancel_payment(payment_id)
        return (
            remote.get("id") == payment_id
            and remote.get("status") in mollie.UNPAID_FINAL_STATUSES
        )
    except mollie.MollieError:
        # Even with checkout creation disabled, old links can still be live.
        # Leave uncertain rows for the webhook or a subsequent retry.
        return False


def close_manual_payment_checkouts(registration_id):
    """Retire existing card links before accepting cash or a bank transfer.

    Ask providers before taking row locks. Publish each proven closure even
    when another checkout fails. A webhook or changed checkout identity wins
    over our snapshot, so never overwrite it with CANCELLED.
    """
    rows = list(_pending_checkouts(registration_id).order_by("pk"))
    if not rows:
        return True
    closed = []
    sumup = None
    for row in rows:
        if row.provider == PaymentTransaction.Provider.MOLLIE:
            if _close_mollie_for_cash(row.mollie_payment_id):
                closed.append(row)
        elif row.provider == PaymentTransaction.Provider.SUMUP:
            sumup = sumup or SumUpClient()
            if sumup.deactivate_checkout(row.sumup_checkout_id):
                closed.append(row)

    count = 0
    with transaction.atomic():
        # Django admin wraps the entire POST in an outer transaction. Lock
        # the full set in order before an UPDATE can take a later row first.
        lock_manual_payment_rows(registration_id)
        for row in closed:
            count += (
                _pending_checkouts(registration_id)
                .filter(
                    pk=row.pk,
                    provider=row.provider,
                    mollie_payment_id=row.mollie_payment_id,
                    sumup_checkout_id=row.sumup_checkout_id,
                )
                .update(
                    status=PaymentTransaction.Status.CANCELLED,
                    failure_reason="Checkout closed before manual payment confirmation.",
                    updated_at=timezone.now(),
                )
            )
    return count == len(rows)


def lock_manual_payment_rows(registration_id):
    """Serialize with callbacks before taking the event and seat locks."""
    list(
        _seat_payments(registration_id)
        .select_for_update()
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def manual_payment_blocked(registration, expected):
    """Check again while holding the event and registration locks.

    A creator can commit while we wait for the event. Never lock a late
    payment here (it would invert the callback order). New creators must
    acquire the same event lock and recheck payment_confirmed before opening.
    A reused registration may have PAID rows from a previous booking.
    """
    return (
        registration is None
        or registration.event_id != expected.event_id
        or registration.user_id != expected.user_id
        or registration.registered_at != expected.registered_at
        or registration.resale_source_registration_id
        != expected.resale_source_registration_id
        or _pending_checkouts(registration.pk).exists()
        or _seat_payments(registration.pk)
        .filter(
            provider=PaymentTransaction.Provider.MOLLIE,
            status=PaymentTransaction.Status.PAID,
            created_at__gte=registration.registered_at,
        )
        .exists()
        or EventCheckoutCreationClaim.objects.filter(
            registration_id=registration.pk
        ).exists()
    )


def record_cash_payment(registration_id, *, actor):
    """Record door cash for ``registration_id``; return the registration.

    Raises ``CashPaymentRefused`` with a coach-facing reason and records
    nothing when the row is not payable, when an open card checkout cannot be
    closed (that would be a double charge), or when a curated seat's group is
    no longer certified.
    """
    from crush_lu.services.curated_group_workflow import (
        lock_event_group_payment_state,
        registration_has_certified_payable_group,
        requires_curated_group_certification,
    )
    from crush_lu.services.credits import settle_pending_resale_credit
    from crush_lu.views_payments import (
        _send_member_cancellation_safely,
        _send_registration_confirmation_safely,
    )

    preview = EventRegistration.objects.select_related("event").get(pk=registration_id)
    reason = cash_payment_refusal(preview, preview.event)
    if reason is not None:
        raise CashPaymentRefused(reason)

    # Commit proven closures even if a later seat check refuses the cash.
    if not close_manual_payment_checkouts(registration_id):
        raise CashPaymentRefused(
            _(
                "This member still has an open card checkout that could not be "
                "closed. Recording cash now could charge them twice; ask staff "
                "to check it."
            )
        )

    # Phase 2: record the cash under the same locks as checkout creation.
    with transaction.atomic():
        lock_manual_payment_rows(registration_id)
        event = MeetupEvent.objects.select_for_update().get(pk=preview.event_id)
        if requires_curated_group_certification(event):
            event, _groups = lock_event_group_payment_state(event.pk)

        lock_ids = [registration_id]
        if preview.resale_source_registration_id:
            lock_ids.append(preview.resale_source_registration_id)
        locked = {
            row.pk: row
            for row in EventRegistration.objects.select_for_update()
            .filter(pk__in=lock_ids)
            .order_by("pk")
        }
        registration = locked.get(registration_id)
        if manual_payment_blocked(registration, preview):
            raise CashPaymentRefused(
                _(
                    "The registration or card payment changed. Reload and check before taking cash."
                )
            )
        if event.registration_fee != preview.event.registration_fee:
            raise CashPaymentRefused(
                _(
                    "The event price changed while payment was being prepared. Please try again."
                )
            )

        reason = cash_payment_refusal(registration, event)
        if reason is not None:
            raise CashPaymentRefused(reason)
        if requires_curated_group_certification(
            event
        ) and not registration_has_certified_payable_group(registration, event=event):
            raise CashPaymentRefused(
                _(
                    "This curated seat no longer belongs to a complete group. "
                    "Ask staff to repair the group first."
                )
            )

        paid_at = timezone.now()
        registration.payment_confirmed = True
        registration.payment_date = paid_at
        if registration.status == "pending":
            registration.status = "confirmed"
        registration.save(update_fields=["payment_confirmed", "payment_date", "status"])

        PaymentTransaction.objects.create(
            # The admin's CRUSH-MANUAL-<registration id>- shape: reports recover
            # the seat from it once the registration FK is gone.
            transaction_reference=(
                f"CRUSH-MANUAL-{registration.pk}-{uuid.uuid4().hex[:8]}"
            ),
            provider=PaymentTransaction.Provider.MANUAL,
            amount=event.registration_fee,
            currency="EUR",
            status=PaymentTransaction.Status.PAID,
            purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
            user=registration.user,
            event_registration=registration,
            paid_at=paid_at,
            raw_response={
                "recorded_by_coach_user_id": getattr(actor, "pk", None),
                "method": "cash_at_door",
            },
        )

        source = locked.get(registration.resale_source_registration_id)
        resale_credits = settle_pending_resale_credit(
            registration, source_registration=source
        )
        if resale_credits:
            transaction.on_commit(
                partial(
                    _send_member_cancellation_safely,
                    source or registration,
                    resale_credits,
                    recipient_user=resale_credits[0].user,
                )
            )
        transaction.on_commit(
            partial(_send_registration_confirmation_safely, registration)
        )

    logger.info(
        "Cash payment recorded at the door for registration %s by user %s",
        registration_id,
        getattr(actor, "pk", None),
    )
    return registration
