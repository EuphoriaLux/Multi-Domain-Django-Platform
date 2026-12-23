"""What still needs a person: the attention queue and the coach tile.

Three sources, each already durable, so this module only reads:

* open ``BookingCase`` rows: money that landed where no rule settles it;
* ``BookingNotice`` rows that failed for good, or that should have been
  picked up by the timer and were not;
* members given a seat from the waitlist whom no email or push reached.

The staff page shows all three. Coaches only get what they can act on, which
is contacting a member of an event they are assigned to; money stays with
staff. Design: registration reliability plan, PR 5 (2026-12-21).
"""

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.booking_notices import BookingNotice
from crush_lu.models.events import EventRegistration

# The timer runs every two minutes, so a row due for this long means the timer
# is not running or the outbox was switched off with rows still in it.
OVERDUE_AFTER = timedelta(minutes=15)
# A page is a work list, not an archive: the admin changelists hold the rest.
PAGE_LIMIT = 100

NEXT_STEPS = {
    BookingCase.Kind.CAPTURE_WITHOUT_SEAT: "Restore the seat, issue credit, or refund",
    BookingCase.Kind.STALE_PRICE: "Ask for a top-up, issue credit, or refund",
    BookingCase.Kind.DUPLICATE_CAPTURE: "Refund the second charge in Mollie",
    BookingCase.Kind.CAPTURE_AFTER_MANUAL: "Refund the card charge in Mollie",
    BookingCase.Kind.UNATTRIBUTED_CAPTURE: "Find the member, then credit or refund",
    BookingCase.Kind.AMOUNT_MISMATCH: "Compare the amount in Mollie",
    BookingCase.Kind.PAYMENT_UNCERTAIN: "Check the payment in Mollie",
}

# What each email tells the member. Once the registration has another status the
# email is out of date, and so is the reason to call about it.
STATUSES_ANNOUNCED = {
    BookingNotice.Kind.REGISTRATION_RECEIVED: {"confirmed", "attended"},
    BookingNotice.Kind.PAYMENT_CONFIRMED: {"confirmed", "attended"},
    BookingNotice.Kind.WAITLIST_JOINED: {"waitlist"},
    BookingNotice.Kind.PAYMENT_PENDING: {"pending"},
}


def open_cases():
    """Oldest first: the member who has waited longest is on top."""
    return (
        BookingCase.objects.filter(status=BookingCase.Status.OPEN)
        .select_related("user", "registration__event")
        .order_by("opened_at", "pk")
    )


def stuck_notices(now=None):
    """Failed for good, or due so long ago that nothing is delivering them."""
    now = now or timezone.now()
    late = now - OVERDUE_AFTER
    return (
        BookingNotice.objects.filter(
            Q(status=BookingNotice.Status.FAILED)
            | Q(status=BookingNotice.Status.PENDING, next_attempt_at__lt=late)
            | Q(
                status=BookingNotice.Status.PENDING,
                next_attempt_at__isnull=True,
                created_at__lt=late,
            )
            | Q(status=BookingNotice.Status.SENDING, claimed_at__lt=late)
        )
        .select_related("user", "registration__event")
        .order_by("created_at", "pk")
    )


def unreached_promotions(now=None):
    """Same rule as the banner on the coach event page, across all events.

    Left out: a promotion made in the last few minutes, whose notice may still
    be on its way, and one whose failed notice is already in the queue.
    """
    now = now or timezone.now()
    Reached = EventRegistration.PromotionNotice
    return (
        EventRegistration.objects.filter(
            status__in=["confirmed", "pending"],
            waitlist_promoted_at__lt=now - OVERDUE_AFTER,
            event__date_time__gt=now,
            event__is_cancelled=False,
        )
        .exclude(promotion_notice__in=[Reached.EMAIL, Reached.PUSH])
        .exclude(
            pk__in=stuck_notices(now)
            .filter(
                kind=BookingNotice.Kind.WAITLIST_PROMOTED,
                registration__isnull=False,
            )
            .order_by()
            .values("registration_id")
        )
        .select_related("user", "event")
        .order_by("event__date_time", "pk")
    )


def attention_count():
    """Badge on the crush-admin index."""
    return (
        open_cases().count() + stuck_notices().count() + unreached_promotions().count()
    )


def coach_unreached_members(event, coach, viewer, registrations):
    """Registrations whose booking email failed, for the event's own coaches.

    ``registrations`` is the roster the page already loaded: a member who has
    since cancelled is not on it and needs no call from the coach. Waitlist
    promotions are left out because the page has its own banner for them.
    """
    if event.is_cancelled or event.date_time <= timezone.now():
        return []
    if not (
        viewer.is_superuser
        or event.coaches.filter(pk=coach.pk, is_active=True).exists()
    ):
        return []
    failed = BookingNotice.objects.filter(
        status=BookingNotice.Status.FAILED,
        registration__event=event,
        kind__in=STATUSES_ANNOUNCED,
    ).values_list("registration_id", "kind", "payload")
    by_registration = {r.pk: r for r in registrations}
    unreached = set()
    for registration_id, kind, payload in failed:
        registration = by_registration.get(registration_id)
        if (
            registration is not None
            and registration.status in STATUSES_ANNOUNCED[kind]
            # A failure from before they cancelled and signed up again.
            and payload.get("registered_at") == registration.registered_at.isoformat()
        ):
            unreached.add(registration_id)
    return [r for r in registrations if r.pk in unreached]
