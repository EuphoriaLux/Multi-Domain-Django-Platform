"""What a member should be told about their booking when it is not plain.

Read-only and local: rows the member already owns, never a provider call. The
event page and "My events" ask here, so both give the same answer. ``None``
means the ordinary status card says it all.

States:

* ``review``: we hold a payment that did not turn into a seat; staff have an
  open ``BookingCase``. Do not pay again.
* ``review_duplicate``: the seat is fine, a second charge is being sorted out.
* ``processing``: a checkout is open or a payment is on its way.
* ``released`` / ``released_credit``: the unpaid seat went back to the pool
  (services.abandoned_checkouts), with or without a late payment as credit.

Design: registration reliability plan, PR 4 (2026-12-21).
"""

from dataclasses import dataclass
from datetime import datetime

from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.credits import CrushCredit
from crush_lu.models.events import EventRegistration
from crush_lu.models.payments import PaymentTransaction
from crush_lu.services.abandoned_checkouts import (
    RELEASE_AFTER,
    RELEASE_AFTER_REMINDER,
)

REVIEW = "review"
REVIEW_DUPLICATE = "review_duplicate"
PROCESSING = "processing"
RELEASED = "released"
RELEASED_CREDIT = "released_credit"

_DUPLICATE_KINDS = (
    BookingCase.Kind.DUPLICATE_CAPTURE,
    BookingCase.Kind.CAPTURE_AFTER_MANUAL,
)
# PAYMENT_UNCERTAIN is left out: for the member that is still "processing".
_REVIEW_KINDS = (
    BookingCase.Kind.CAPTURE_WITHOUT_SEAT,
    BookingCase.Kind.STALE_PRICE,
    BookingCase.Kind.AMOUNT_MISMATCH,
)


@dataclass(frozen=True, slots=True)
class BookingStatus:
    state: str
    # When an unpaid seat may be released; None for a seat that is not at risk.
    held_until: datetime | None = None


def open_payments(registration):
    """This cycle's Mollie checkouts whose outcome we do not know yet."""
    return PaymentTransaction.objects.filter(
        event_registration_id=registration.pk,
        provider=PaymentTransaction.Provider.MOLLIE,
        purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
        status=PaymentTransaction.Status.PENDING,
        created_at__gte=registration.registered_at,
    ).exclude(mollie_payment_id="")


def _held_until(registration, checkout_opened_at):
    if registration.event.uses_curated_registration:
        # The abandoned-checkout sweep never releases a curated seat.
        return None
    until = checkout_opened_at + RELEASE_AFTER
    if registration.checkout_reminder_at:
        until = max(until, registration.checkout_reminder_at + RELEASE_AFTER_REMINDER)
    return until


def statuses_for(registrations):
    """``{registration_id: BookingStatus}`` in two queries for a whole list."""
    by_id = {registration.pk: registration for registration in registrations}
    if not by_id:
        return {}
    found = {}
    for payment in PaymentTransaction.objects.filter(
        event_registration_id__in=[
            pk
            for pk, registration in by_id.items()
            if registration.status == "pending" and not registration.payment_confirmed
        ],
        provider=PaymentTransaction.Provider.MOLLIE,
        purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
        status=PaymentTransaction.Status.PENDING,
    ).exclude(mollie_payment_id=""):
        registration = by_id[payment.event_registration_id]
        if payment.created_at < registration.registered_at:
            continue
        until = _held_until(registration, payment.created_at)
        known = found.get(registration.pk)
        if known and known.held_until and until:
            until = max(until, known.held_until)
        found[registration.pk] = BookingStatus(PROCESSING, until)

    for registration_id, kind in BookingCase.objects.filter(
        registration_id__in=by_id,
        status=BookingCase.Status.OPEN,
        kind__in=_REVIEW_KINDS + _DUPLICATE_KINDS,
    ).values_list("registration_id", "kind"):
        if kind in _REVIEW_KINDS:
            found[registration_id] = BookingStatus(REVIEW)
        elif registration_id not in found or found[registration_id].state == PROCESSING:
            found[registration_id] = BookingStatus(REVIEW_DUPLICATE)
    return found


def status_for(registration):
    return statuses_for([registration]).get(registration.pk)


def released_seat(user, event):
    """The status of a seat we released ourselves, or None.

    Only the sweep's own cancellation: a member who cancelled knows they did.
    """
    registration = EventRegistration.objects.filter(
        event=event, user=user, status="cancelled", checkout_released_at__isnull=False
    ).first()
    if (
        registration is None
        or registration.cancelled_at != registration.checkout_released_at
    ):
        return None
    credited = CrushCredit.objects.filter(
        user=user,
        source_registration=registration,
        reason=CrushCredit.Reason.SEAT_RELEASED_UNPAID,
        issued_at__gte=registration.registered_at,
    ).exists()
    return BookingStatus(RELEASED_CREDIT if credited else RELEASED)
