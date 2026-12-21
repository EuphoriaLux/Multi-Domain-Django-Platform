"""Offer a seat that a lost promotion left free to the waitlist (D3).

A cancellation made outside the member's own cancel page (admin, coach, shell)
promotes the waitlist in an ``on_commit`` callback. If the worker dies between
the commit and that callback, the seat stays free, the waitlist keeps waiting
and nothing ever looks again. This sweep does the missed promotion.

It only looks at events where a cancellation is at least ``FREE_AFTER`` old, so
the ordinary path always goes first, and it promotes through
``_promote_from_waitlist``: the same order, gender pools, Premium reserve and
capacity rules as every other promotion. Curated events are left alone; their
seats belong to a certified group.

Runs in the ``BookingNoticeDispatch`` tick, before the notices, only with
``FREE_SEAT_SWEEP_ENABLED`` and the outbox ``on`` (the promoted member must be
told reliably). Known limit: staff who move a seated member back to the
waitlist of an event with another free, cancelled seat may see them promoted
again. Design: registration reliability plan, PR 3 (2026-12-21).
"""

import logging
import time
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from crush_lu.models.events import EventRegistration, MeetupEvent

logger = logging.getLogger(__name__)

FREE_AFTER = timedelta(minutes=15)
LOOK_BACK = timedelta(days=7)
MAX_EVENTS = 5
BUDGET_SECONDS = 10
# An event whose waitlist cannot be promoted (a full gender pool) is not
# locked again on every two-minute tick.
RECHECK_SECONDS = 600


def candidate_event_ids(now=None):
    now = now or timezone.now()
    freed = EventRegistration.objects.filter(
        status="cancelled",
        cancelled_at__lte=now - FREE_AFTER,
        cancelled_at__gte=now - LOOK_BACK,
        event__is_published=True,
        event__is_cancelled=False,
        event__date_time__gt=now,
    ).values("event_id")
    return list(
        EventRegistration.objects.filter(status="waitlist", event_id__in=freed)
        .order_by("event__date_time", "event_id")
        .values_list("event_id", flat=True)
        .distinct()
    )


def _promote_event(event_id, now):
    from crush_lu.notification_service import announce_waitlist_promotions
    from crush_lu.views_events import _promote_from_waitlist

    promoted = []
    with transaction.atomic():
        event = MeetupEvent.objects.select_for_update().get(pk=event_id)
        if not event.accepts_waitlist_promotion or event.uses_curated_registration:
            return promoted
        if EventRegistration.objects.filter(
            event=event, status="cancelled", cancelled_at__gt=now - FREE_AFTER
        ).exists():
            # A fresh cancellation is still being handled by its own path.
            return promoted
        while not event.is_full:
            registration = _promote_from_waitlist(event)
            if registration is None:
                break
            promoted.append(registration)
        if promoted:
            announce_waitlist_promotions(promoted)
    return promoted


def run(*, now=None):
    """One bounded pass. Returns ``{"free_seats_promoted": n}`` or ``{}``."""
    from crush_lu.services import booking_notices

    if (
        not getattr(settings, "FREE_SEAT_SWEEP_ENABLED", False)
        or booking_notices.outbox_mode() != booking_notices.ON
    ):
        return {}
    now = now or timezone.now()
    started = time.monotonic()
    counts, looked = {}, 0
    for event_id in candidate_event_ids(now):
        if looked >= MAX_EVENTS or time.monotonic() - started > BUDGET_SECONDS:
            break
        if not cache.add(f"free-seat-sweep:{event_id}", 1, RECHECK_SECONDS):
            continue
        looked += 1
        try:
            promoted = _promote_event(event_id, now)
        except Exception:  # noqa: BLE001 - one event must not stop the pass
            logger.exception("[free_seat_sweep] event %s failed", event_id)
            counts["free_seat_error"] = counts.get("free_seat_error", 0) + 1
            continue
        if promoted:
            counts["free_seats_promoted"] = counts.get("free_seats_promoted", 0) + len(
                promoted
            )
            # A WARNING: each one is a promotion the normal path lost.
            logger.warning(
                "[free_seat_sweep] event %s: promoted registrations %s",
                event_id,
                [registration.pk for registration in promoted],
            )
    return counts
