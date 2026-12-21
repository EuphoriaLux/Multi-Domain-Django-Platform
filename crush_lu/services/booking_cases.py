"""Open and close ``BookingCase`` rows (see crush_lu/models/booking_cases.py).

``open_case`` is called inside the transaction that records the payment, so
the case commits or rolls back with it. It never raises for a duplicate: the
dedupe key makes a webhook repeat or reconcile pass land on the same row.
"""

import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from crush_lu.models.booking_cases import BookingCase

logger = logging.getLogger(__name__)


def _dedupe_key(kind, payment=None, registration=None):
    if payment is not None:
        return f"{kind}:payment:{payment.pk}"
    if registration is not None:
        return f"{kind}:registration:{registration.pk}:{registration.registered_at:%Y%m%d%H%M%S%f}"
    raise ValueError("A booking case needs a payment or a registration")


def open_case(kind, *, payment=None, registration=None, detail=""):
    """Open (or return the existing) case. Returns ``(case, created)``."""
    if registration is None and payment is not None and payment.event_registration_id:
        registration = payment.event_registration
    user_id = getattr(payment, "user_id", None) or getattr(
        registration, "user_id", None
    )
    key = _dedupe_key(kind, payment=payment, registration=registration)
    defaults = {
        "kind": kind,
        "payment": payment,
        "registration": registration,
        "user_id": user_id,
        "payment_reference": getattr(payment, "transaction_reference", "") or "",
        "provider_payment_id": (
            getattr(payment, "mollie_payment_id", "")
            or getattr(payment, "sumup_checkout_id", "")
            or ""
        )[:64],
        "amount": getattr(payment, "amount", None),
        "event_id_snapshot": getattr(registration, "event_id", None),
        "registration_id_snapshot": getattr(registration, "pk", None),
        "detail": detail,
    }
    try:
        # A savepoint, so a concurrent insert of the same key cannot break
        # the caller's payment transaction.
        with transaction.atomic():
            case, created = BookingCase.objects.get_or_create(
                dedupe_key=key, defaults=defaults
            )
    except IntegrityError:
        case, created = BookingCase.objects.get(dedupe_key=key), False
    if created:
        # ERROR, not WARNING: it needs a person, and only ERROR reaches the
        # console log that infra/booking-alerts.bicep reads.
        logger.error(
            "[booking_case] opened %s case %s for payment %s registration %s",
            kind,
            case.pk,
            defaults["payment_reference"] or "-",
            defaults["registration_id_snapshot"] or "-",
        )
    return case, created


def resolve_case(case, *, actor, note=""):
    """Close an open case; returns False when it was already resolved."""
    updated = BookingCase.objects.filter(
        pk=case.pk, status=BookingCase.Status.OPEN
    ).update(
        status=BookingCase.Status.RESOLVED,
        resolved_at=timezone.now(),
        resolved_by=actor,
        resolution_note=note,
    )
    return bool(updated)
