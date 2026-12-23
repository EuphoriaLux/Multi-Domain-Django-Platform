"""Claim, deliver and settle durable notice rows (``BookingNotice``).

The same mechanics as the curated-group outbox
(``crush_lu/services/curated_group_notifications.py``): a row is claimed under
a row lock with a fresh token and a lease, delivered outside any transaction,
then settled only if the token still matches. Added here, which the curated
outbox lacks: exponential backoff (``next_attempt_at``), a terminal ``failed``
state after ``MAX_ATTEMPTS``, a wall-clock budget, and ``skip_locked`` so two
timer runs never fight over the same rows.

The curated outbox keeps its own code unchanged; the dispatch endpoint only
drives it on a timer (``drain_curated``), with a cap on attempts because it
has no backoff of its own.

Handlers are registered per kind with ``@handler(kind)`` and return
``Outcome``. Design: registration reliability plan, PR 2 (2026-12-21).
"""

import logging
import time as monotonic_clock
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from crush_lu.models.booking_notices import BookingNotice

logger = logging.getLogger(__name__)

# Delay before attempt n+1 after attempt n failed (n = 1..5). Attempt 6 is
# the last: if it fails too the row is FAILED and shows in the attention queue.
BACKOFF = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=60),
    timedelta(hours=6),
)
MAX_ATTEMPTS = len(BACKOFF) + 1
LEASE = timedelta(minutes=10)
TERMINAL = {
    BookingNotice.Status.SENT,
    BookingNotice.Status.SUPPRESSED,
    BookingNotice.Status.STALE,
    BookingNotice.Status.FAILED,
    BookingNotice.Status.SHADOW,
}


@dataclass(frozen=True, slots=True)
class Outcome:
    """What a handler did. ``result`` is sent, suppressed, stale or retry."""

    result: str
    error: str = ""
    channels: tuple = ()


SENT = "sent"
SUPPRESSED = "suppressed"
STALE = "stale"
RETRY = "retry"

_HANDLERS = {}


def handler(kind):
    """Register the delivery function for one ``BookingNotice.Kind``."""

    def register(func):
        _HANDLERS[kind] = func
        return func

    return register


def registered_handler(kind):
    return _HANDLERS.get(kind)


def backoff_after(attempt_count):
    """Delay before the next attempt, or None when attempts are used up."""
    if attempt_count >= MAX_ATTEMPTS:
        return None
    return BACKOFF[max(0, attempt_count - 1)]


def due(now=None):
    """Rows a dispatch run may claim: due pending rows and expired leases."""
    now = now or timezone.now()
    return BookingNotice.objects.filter(
        Q(status=BookingNotice.Status.PENDING)
        & (Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
        | Q(status=BookingNotice.Status.SENDING, claimed_at__lt=now - LEASE)
        | Q(status=BookingNotice.Status.SENDING, claimed_at__isnull=True)
    )


def claim(notice_id, now=None):
    """Take the row for one attempt. Returns ``(notice, token)`` or None."""
    now = now or timezone.now()
    with transaction.atomic():
        notice = (
            BookingNotice.objects.select_for_update(skip_locked=True)
            .filter(pk=notice_id)
            .first()
        )
        if notice is None or notice.status in TERMINAL:
            return None
        if notice.status == BookingNotice.Status.PENDING and (
            notice.next_attempt_at is not None and notice.next_attempt_at > now
        ):
            return None
        if (
            notice.status == BookingNotice.Status.SENDING
            and notice.claimed_at is not None
            and notice.claimed_at >= now - LEASE
        ):
            return None
        if notice.attempt_count >= MAX_ATTEMPTS:
            # Every attempt was claimed and the last worker never came back.
            notice.status = BookingNotice.Status.FAILED
            notice.claim_token = None
            notice.claimed_at = None
            notice.next_attempt_at = None
            notice.last_error = "Worker stopped during the last attempt."
            notice.save(
                update_fields=[
                    "status",
                    "claim_token",
                    "claimed_at",
                    "next_attempt_at",
                    "last_error",
                ]
            )
            logger.error(
                "[booking_notice] %s notice %s failed: worker stopped",
                notice.kind,
                notice.pk,
            )
            return None
        notice.status = BookingNotice.Status.SENDING
        notice.claim_token = uuid.uuid4()
        notice.claimed_at = now
        notice.attempt_count += 1
        notice.save(
            update_fields=["status", "claim_token", "claimed_at", "attempt_count"]
        )
        return notice, notice.claim_token


def settle(notice_id, token, outcome, now=None):
    """Record one attempt's outcome if the claim is still ours."""
    now = now or timezone.now()
    with transaction.atomic():
        locked = (
            BookingNotice.objects.select_for_update()
            .filter(
                pk=notice_id,
                claim_token=token,
                status=BookingNotice.Status.SENDING,
            )
            .first()
        )
        if locked is None:
            return "skipped"
        locked.claim_token = None
        locked.claimed_at = None
        locked.last_error = (outcome.error or "")[:255]
        if outcome.channels:
            reached = set(filter(None, locked.channels_reached.split(",")))
            reached.update(outcome.channels)
            locked.channels_reached = ",".join(sorted(reached))[:64]
        result = outcome.result
        if result == SENT:
            locked.status = BookingNotice.Status.SENT
            locked.sent_at = now
            locked.next_attempt_at = None
        elif result == SUPPRESSED:
            locked.status = BookingNotice.Status.SUPPRESSED
            locked.next_attempt_at = None
        elif result == STALE:
            locked.status = BookingNotice.Status.STALE
            locked.next_attempt_at = None
        else:
            delay = backoff_after(locked.attempt_count)
            if delay is None:
                locked.status = BookingNotice.Status.FAILED
                locked.next_attempt_at = None
                result = "failed"
                logger.error(
                    "[booking_notice] %s notice %s failed after %s attempts: %s",
                    locked.kind,
                    locked.pk,
                    locked.attempt_count,
                    locked.last_error or "-",
                )
            else:
                locked.status = BookingNotice.Status.PENDING
                locked.next_attempt_at = now + delay
        locked.save(
            update_fields=[
                "status",
                "claim_token",
                "claimed_at",
                "last_error",
                "channels_reached",
                "sent_at",
                "next_attempt_at",
            ]
        )
    return result


def deliver_one(notice_id, now=None):
    """Claim, deliver and settle one row. Returns the outcome name."""
    claimed = claim(notice_id, now=now)
    if claimed is None:
        return "skipped"
    notice, token = claimed
    func = registered_handler(notice.kind)
    if func is None:
        outcome = Outcome(RETRY, f"No handler for {notice.kind}.")
    else:
        try:
            outcome = func(notice)
        except Exception as exc:  # noqa: BLE001 - an outage stays retryable
            logger.exception("[booking_notice] %s delivery raised", notice_id)
            outcome = Outcome(RETRY, type(exc).__name__)
    return settle(notice_id, token, outcome, now=now)


def dispatch(*, notice_ids=None, limit=50, budget_seconds=40, now=None):
    """One bounded run over due rows (or just ``notice_ids``). Returns counts.

    Never-attempted rows go first, then the oldest. Each selected row gets at
    most one attempt per run; rows left over stay due for the next run.
    """
    queryset = due(now)
    if notice_ids is not None:
        queryset = queryset.filter(pk__in=list(notice_ids))
    ids = list(
        queryset.order_by("attempt_count", "created_at", "pk").values_list(
            "pk", flat=True
        )[: max(1, int(limit))]
    )
    started = monotonic_clock.monotonic()
    counts = {}
    for notice_id in ids:
        if monotonic_clock.monotonic() - started > budget_seconds:
            counts["deferred"] = counts.get("deferred", 0) + 1
            continue
        outcome = deliver_one(notice_id, now=now)
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


# -- curated-group outbox on the same timer -------------------------------

CURATED_MAX_ATTEMPTS = MAX_ATTEMPTS
CURATED_LIMIT = 20


def drain_curated(now=None):
    """Retry curated notices nothing else retries; off unless switched on.

    The curated outbox is delivered inline after the transition and by hand
    from the admin. This gives its PENDING rows a timer, but only up to
    ``CURATED_MAX_ATTEMPTS`` attempts in all, since it has no backoff.
    """
    if not getattr(settings, "BOOKING_NOTICE_DRAIN_CURATED", False):
        return {}
    from crush_lu.models.events import CuratedGroupNotification
    from crush_lu.services.curated_group_notifications import (
        deliver_curated_group_notifications,
    )

    now = now or timezone.now()
    ids = list(
        CuratedGroupNotification.objects.filter(
            status=CuratedGroupNotification.Status.PENDING,
            attempt_count__lt=CURATED_MAX_ATTEMPTS,
            created_at__gte=now - timedelta(days=7),
        )
        .order_by("attempt_count", "created_at", "pk")
        .values_list("pk", flat=True)[:CURATED_LIMIT]
    )
    if not ids:
        return {}
    batch = deliver_curated_group_notifications(notice_ids=ids, limit=CURATED_LIMIT)
    return {
        "curated_sent": batch.sent,
        "curated_retry": batch.failed,
        "curated_stale": batch.cancelled,
    }
