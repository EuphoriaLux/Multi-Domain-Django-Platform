"""Write ``BookingNotice`` rows inside the transaction that changes a booking.

``enqueue`` is the one entry point the booking paths call. What it does
depends on ``BOOKING_NOTICE_OUTBOX_ENABLED``:

* ``off`` (default): nothing; the caller keeps its existing inline send.
* ``shadow``: the row is recorded as SHADOW and never delivered; the caller
  still sends inline. Lets staff compare rows with what was really sent.
* ``on``: the row is PENDING, tried once right after commit (``deliver_now``)
  and otherwise delivered by the dispatch timer.

Booking paths do not call ``enqueue`` directly. ``record`` never raises and
answers "does the outbox own this send?": None means the caller must send
inline as before, so exactly one of the two paths sends. ``queue`` wraps both
for callers whose inline send is an ``on_commit`` callback.
Design: registration reliability plan, PR 2 and 3 (2026-12-21).
"""

import hashlib
import logging
from functools import partial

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


def dedupe_key(kind, registration, payment=None, discriminator=""):
    key = (
        f"{kind}:registration:{registration.pk}:"
        f"{registration.registered_at:%Y%m%d%H%M%S%f}"
    )
    if payment is not None:
        key += f":payment:{payment.pk}"
    if discriminator:
        # Hashed: a list of credit ids has no fixed length, the column does.
        key += ":" + hashlib.sha256(str(discriminator).encode()).hexdigest()[:16]
    return key


def enqueue(
    kind, registration, *, payment=None, payload=None, user=None, discriminator=""
):
    """Record one notice for ``registration``. Returns ``(notice, created)``.

    Returns ``(None, False)`` when the outbox is off. Call it inside the
    transaction that makes the change: the row commits or rolls back with it.
    ``discriminator`` separates notices of one kind within one registration
    cycle (a second promotion, a later credit).
    """
    mode = outbox_mode()
    if mode == OFF:
        return None, False
    key = dedupe_key(kind, registration, payment, discriminator)
    defaults = {
        "kind": kind,
        "registration": registration,
        "user_id": user.pk if user is not None else registration.user_id,
        "source_payment": payment,
        "event_id_snapshot": registration.event_id,
        "registration_id_snapshot": registration.pk,
        "payload": {
            "registered_at": registration.registered_at.isoformat(),
            **(payload or {}),
        },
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


def record(kind, registration, **kwargs):
    """``enqueue`` for booking paths: the notice, or None to send inline.

    Never raises: a booking or a captured payment must not roll back because
    its notice could not be written.
    """
    try:
        # Its own savepoint, so a failed write leaves the caller's transaction
        # usable.
        with transaction.atomic():
            notice, _created = enqueue(kind, registration, **kwargs)
    except Exception:  # noqa: BLE001 - fall back to the inline send
        logger.exception(
            "[booking_notice] could not record %s for registration %s",
            kind,
            registration.pk,
        )
        return None
    return notice if outbox_mode() == ON else None


# The attempt right after commit runs inside the member's request (production
# has no task worker), so it is small; the timer takes whatever is left.
FAST_PATH_LIMIT = 3
FAST_PATH_BUDGET_SECONDS = 5


def deliver_now(notices):
    """Try freshly committed notices once. Never raises."""
    from crush_lu.services import notice_outbox

    ids = [notice.pk for notice in notices if notice is not None]
    if not ids:
        return
    try:
        notice_outbox.dispatch(
            notice_ids=ids,
            limit=FAST_PATH_LIMIT,
            budget_seconds=FAST_PATH_BUDGET_SECONDS,
        )
    except Exception:  # noqa: BLE001 - the rows stay due for the timer
        logger.exception("[booking_notice] fast path failed for %s", ids)


def queue(kind, registration, *, inline, **kwargs):
    """Record a notice and deliver it after commit; ``inline`` when not ``on``."""
    notice = record(kind, registration, **kwargs)
    transaction.on_commit(inline if notice is None else partial(deliver_now, [notice]))


def request_language(request):
    """What a member with no stored language read when they acted."""
    return {"language": getattr(request, "LANGUAGE_CODE", "") or ""}


def record_registration(registration, request):
    """The notice a new sign-up gets, by the status it was admitted with."""
    Kind = BookingNotice.Kind
    kind = {
        "confirmed": Kind.REGISTRATION_RECEIVED,
        "waitlist": Kind.WAITLIST_JOINED,
        "pending": Kind.PAYMENT_PENDING,
    }.get(registration.status)
    if kind is None:
        return None
    return record(kind, registration, payload=request_language(request))


def record_cancellation(
    registration,
    credits,
    *,
    awaiting_resale=False,
    recipient_user=None,
    cash_refunded=False,
    payload=None,
):
    """The cancellation email. Ids and flags only: no text, no address."""
    credit_ids = sorted(credit.pk for credit in credits or [])
    return record(
        BookingNotice.Kind.CANCELLATION_CONFIRMED,
        registration,
        user=recipient_user,
        payload={
            "credit_ids": credit_ids,
            "awaiting_resale": bool(awaiting_resale),
            "cash_refunded": bool(cash_refunded),
            **(payload or {}),
        },
        # The late "your share was issued" email is a second, real notice.
        discriminator=(
            f"{getattr(recipient_user, 'pk', registration.user_id)}:"
            f"{credit_ids}:{bool(awaiting_resale)}:{bool(cash_refunded)}:"
            f"{registration.cancelled_at}"
        ),
    )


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


def close_by_staff(notice_id, *, actor):
    """Staff action: the member was told another way; stop trying.

    Conditional on the row still waiting, so a delivery that settles at the
    same moment keeps its own outcome. Returns whether a row was closed.
    """
    return bool(
        BookingNotice.objects.filter(
            pk=notice_id,
            status__in=[BookingNotice.Status.FAILED, BookingNotice.Status.PENDING],
        ).update(
            status=BookingNotice.Status.STALE,
            next_attempt_at=None,
            last_error=f"Closed by staff (user {actor.pk}).",
        )
    )
