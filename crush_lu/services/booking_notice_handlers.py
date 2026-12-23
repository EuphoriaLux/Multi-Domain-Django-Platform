"""What each ``BookingNotice`` kind sends, and when it no longer applies.

Every handler re-reads the registration first: a notice can be delivered
minutes or hours after the change it announces, and nobody may be told about a
seat they no longer hold. Consent is checked before the send, so a refusal ends
as ``suppressed`` and is not retried as if the mail server had failed. The email
helpers keep their own checks and templates; nothing here writes text.

Imported from ``CrushLuConfig.ready`` so the handlers are always registered.
Design: registration reliability plan, PR 3 (2026-12-21).
"""

import time

from django.conf import settings
from django.utils import timezone, translation
from django.utils.dateparse import parse_datetime

from crush_lu.models.booking_notices import BookingNotice
from crush_lu.models.credits import CrushCredit
from crush_lu.models.events import SEAT_HOLDING_STATUSES, EventRegistration
from crush_lu.services.notice_outbox import (
    RETRY,
    SENT,
    STALE,
    SUPPRESSED,
    Outcome,
    handler,
)

Kind = BookingNotice.Kind

# Email plus every push provider for one promoted member; well under the lease.
PROMOTION_BUDGET_SECONDS = 20


def _registration(notice):
    if notice.registration_id is None:
        return None
    return (
        EventRegistration.objects.select_related("event", "user__crushprofile")
        .filter(pk=notice.registration_id)
        .first()
    )


def _same_cycle(notice, registration):
    """False once the member cancelled and signed up again."""
    recorded = parse_datetime(notice.payload.get("registered_at") or "")
    return recorded is None or recorded == registration.registered_at


def _language(notice):
    """Fallback for a member with no stored language, never the worker's own."""
    return translation.override(
        notice.payload.get("language") or settings.LANGUAGE_CODE
    )


def _refused(user, email_type):
    from crush_lu.email_helpers import can_send_email

    if not user.is_active or not user.email:
        return Outcome(SUPPRESSED, "No active account or address.")
    if not can_send_email(user, email_type):
        return Outcome(SUPPRESSED, "Unsubscribed from all email, or banned.")
    return None


def _emailed(count):
    if count:
        return Outcome(SENT, channels=("email",))
    return Outcome(RETRY, "Mail delivery returned false.")


def _seat_email(notice, statuses, email_type, send, *, paid=None):
    """Shared body of the notices that describe the seat as it is now."""
    registration = _registration(notice)
    if (
        registration is None
        or not _same_cycle(notice, registration)
        or registration.status not in statuses
        or (paid is not None and registration.payment_confirmed != paid)
        or registration.event.is_cancelled
        or registration.event.end_time <= timezone.now()
    ):
        return Outcome(STALE, "The registration has moved on.")
    refused = _refused(registration.user, email_type)
    if refused:
        return refused
    with _language(notice):
        return _emailed(send(registration))


@handler(Kind.REGISTRATION_RECEIVED)
def registration_received(notice):
    from crush_lu.email_helpers import send_event_registration_confirmation

    return _seat_email(
        notice,
        {"confirmed", "attended"},
        "event_seat_granted",
        send_event_registration_confirmation,
    )


@handler(Kind.PAYMENT_CONFIRMED)
def payment_confirmed(notice):
    from crush_lu.email_helpers import send_event_registration_confirmation

    return _seat_email(
        notice,
        {"confirmed", "attended"},
        "event_seat_granted",
        send_event_registration_confirmation,
        paid=True,
    )


@handler(Kind.WAITLIST_JOINED)
def waitlist_joined(notice):
    from crush_lu.email_helpers import send_event_waitlist_notification

    return _seat_email(
        notice,
        {"waitlist"},
        "event_booking_update",
        send_event_waitlist_notification,
    )


@handler(Kind.PAYMENT_PENDING)
def payment_pending(notice):
    from crush_lu.email_helpers import send_event_payment_pending_notification

    return _seat_email(
        notice,
        {"pending"},
        "event_booking_update",
        send_event_payment_pending_notification,
        paid=False,
    )


def _credits(notice):
    ids = notice.payload.get("credit_ids") or []
    return list(CrushCredit.objects.filter(pk__in=ids).order_by("pk"))


@handler(Kind.CANCELLATION_CONFIRMED)
def cancellation_confirmed(notice):
    from crush_lu.email_helpers import send_event_cancellation_confirmation

    registration = _registration(notice)
    # The recipient can be the earlier holder whose seat was resold.
    if registration is None or notice.user is None:
        return Outcome(STALE, "The registration or member is gone.")
    credits = _credits(notice)
    if (
        not credits
        and not notice.payload.get("cash_refunded")
        and (
            registration.status != "cancelled" or not _same_cycle(notice, registration)
        )
    ):
        # Without money to report, "you are cancelled" is wrong once they are
        # booked again.
        return Outcome(STALE, "The member holds the registration again.")
    refused = _refused(notice.user, "event_booking_update")
    if refused:
        return refused
    with _language(notice):
        return _emailed(
            send_event_cancellation_confirmation(
                notice.user,
                registration.event,
                None,
                credits,
                awaiting_resale=bool(notice.payload.get("awaiting_resale")),
                cash_refunded=bool(notice.payload.get("cash_refunded")),
            )
        )


@handler(Kind.RELEASED_SEAT_CREDIT)
def released_seat_credit(notice):
    from crush_lu.email_helpers import send_released_seat_credit

    registration = _registration(notice)
    credits = _credits(notice)
    if registration is None or not credits:
        return Outcome(STALE, "The registration or credit is gone.")
    refused = _refused(registration.user, "event_released_seat_credit")
    if refused:
        return refused
    with _language(notice):
        return _emailed(send_released_seat_credit(registration, credits))


@handler(Kind.WAITLIST_PROMOTED)
def waitlist_promoted(notice):
    """Email and push; the bell was written with the seat.

    ``notify_waitlist_promotion`` keeps recording what reached the member for
    the coach page. Once a push got through, a retry sends the email alone, so
    a mail outage does not buzz the member's phone six times.
    """
    from crush_lu import email_helpers
    from crush_lu.notification_service import (
        _record_promotion_notice,
        notify_waitlist_promotion,
    )

    def held():
        registration = _registration(notice)
        promoted_at = parse_datetime(notice.payload.get("promoted_at") or "")
        if (
            registration is None
            or registration.waitlist_promoted_at != promoted_at
            or registration.status not in SEAT_HOLDING_STATUSES
            or not registration.event.accepts_waitlist_promotion
        ):
            return None
        return registration

    registration = held()
    if registration is None:
        return Outcome(STALE, "The promoted seat is no longer held.")
    refused = _refused(registration.user, "event_seat_granted")
    pushed = "push" in notice.channels_reached.split(",")

    if pushed:
        if refused:
            return Outcome(SENT, refused.error)
        with _language(notice):
            if registration.status == "pending":
                count = email_helpers.send_event_payment_pending_notification(
                    registration
                )
            else:
                count = email_helpers.send_event_registration_confirmation(registration)
        if count:
            _record_promotion_notice(
                registration, EventRegistration.PromotionNotice.EMAIL
            )
        return _emailed(count)

    marker = EventRegistration.PromotionNotice
    result = notify_waitlist_promotion(
        registration,
        bell_written=registration.promotion_notice
        in (marker.BELL, marker.PUSH, marker.EMAIL),
        deadline=time.monotonic() + PROMOTION_BUDGET_SECONDS,
    )
    if result is None:
        if held() is None:
            return Outcome(STALE, "The promoted seat is no longer held.")
        return Outcome(RETRY, "Promotion notice failed.")
    channels = ("bell",)
    if result.push_success_count:
        channels += ("push",)
    if result.email_sent:
        return Outcome(SENT, channels=channels + ("email",))
    if refused:
        # Not allowed to email: push or the bell is all there is.
        return Outcome(
            SENT if result.push_success_count else SUPPRESSED, refused.error, channels
        )
    return Outcome(RETRY, "Promotion email not sent.", channels)
