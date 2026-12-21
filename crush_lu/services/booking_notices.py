"""Write ``BookingNotice`` rows inside the transaction that changes a booking.

``enqueue`` is the one entry point the booking paths call. What it does
depends on ``BOOKING_NOTICE_OUTBOX_ENABLED``:

* ``off`` (default): nothing; the caller keeps its existing inline send.
* ``shadow``: the row is recorded as SHADOW and never delivered; the caller
  still sends inline. Lets staff compare rows with what was really sent.
* ``on``: the row is PENDING and delivered by the dispatch timer (and, from
  PR 3, a small fast path after commit). The caller must then skip its
  inline send.

Callers ask ``outbox_mode()`` first so the two paths can never both send.
Design: registration reliability plan, PR 2 (2026-12-21).
"""

import logging

from django.conf import settings
from django.db import IntegrityError, transaction

from crush_lu.models.booking_notices import BookingNotice

logger = logging.getLogger(__name__)

OFF = "off"
SHADOW = "shadow"
ON = "on"
MODES = {OFF, SHADOW, ON}


def outbox_mode():
    mode = str(getattr(settings, "BOOKING_NOTICE_OUTBOX_ENABLED", OFF)).lower()
    if mode in {"1", "true", "yes"}:
        return ON
    return mode if mode in MODES else OFF


def dedupe_key(kind, registration, payment=None):
    key = (
        f"{kind}:registration:{registration.pk}:"
        f"{registration.registered_at:%Y%m%d%H%M%S%f}"
    )
    if payment is not None:
        key += f":payment:{payment.pk}"
    return key


def enqueue(kind, registration, *, payment=None, payload=None):
    """Record one notice for ``registration``. Returns ``(notice, created)``.

    Returns ``(None, False)`` when the outbox is off. Call it inside the
    transaction that makes the change: the row commits or rolls back with it.
    """
    mode = outbox_mode()
    if mode == OFF:
        return None, False
    key = dedupe_key(kind, registration, payment)
    defaults = {
        "kind": kind,
        "registration": registration,
        "user_id": registration.user_id,
        "source_payment": payment,
        "event_id_snapshot": registration.event_id,
        "registration_id_snapshot": registration.pk,
        "payload": payload or {},
        "status": (
            BookingNotice.Status.SHADOW
            if mode == SHADOW
            else BookingNotice.Status.PENDING
        ),
    }
    try:
        with transaction.atomic():
            return BookingNotice.objects.get_or_create(
                dedupe_key=key, defaults=defaults
            )
    except IntegrityError:
        return BookingNotice.objects.get(dedupe_key=key), False


def retry_now(notices):
    """Staff action: make FAILED or waiting rows due again. Returns a count."""
    from django.utils import timezone

    return (
        BookingNotice.objects.filter(pk__in=[n.pk for n in notices])
        .filter(status__in=[BookingNotice.Status.FAILED, BookingNotice.Status.PENDING])
        .update(
            status=BookingNotice.Status.PENDING,
            next_attempt_at=timezone.now(),
            # One more full round of attempts after a staff retry.
            attempt_count=0,
        )
    )
