"""Two things a member can do about an uncertain booking, from the event page.

* "Check again": re-read this booking's open Mollie checkouts now, instead of
  waiting for the webhook or the reconcile pass. Never opens or cancels one.
* "Send it again": the registration confirmation email, for a seat they hold.

Both are POST, act only on the signed-in member's own registration and are
limited per member. Design: registration reliability plan, PR 4 (2026-12-21).
"""

import logging

from django.contrib import messages
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .decorators import crush_login_required
from .models.events import EventRegistration
from .services import booking_status, mollie

logger = logging.getLogger(__name__)

CHECK_EVERY_SECONDS = 30
MAX_CHECKOUTS_PER_CHECK = 2
RESENDS_PER_DAY = 3
DAY_SECONDS = 24 * 60 * 60


def _registration(request, event_id):
    return get_object_or_404(
        EventRegistration.objects.select_related("event", "user"),
        event_id=event_id,
        event__is_published=True,
        user=request.user,
    )


def check_payment(registration):
    """Ask Mollie about this booking now: ``(level, message)``, or None when
    the event page explains the result by itself."""
    from .views_mollie import sync_mollie_payment

    if not cache.add(
        f"booking-payment-check:{registration.pk}", 1, CHECK_EVERY_SECONDS
    ):
        return messages.INFO, _("We just checked. Please wait a moment and try again.")

    failed = False
    for payment in booking_status.open_payments(registration).order_by("-pk")[
        :MAX_CHECKOUTS_PER_CHECK
    ]:
        try:
            sync_mollie_payment(payment)
        except mollie.MollieError as exc:
            failed = True
            logger.warning(
                "Member payment check could not read %s: %s",
                payment.mollie_payment_id,
                exc,
            )
    registration.refresh_from_db()
    status = booking_status.status_for(registration)
    if registration.payment_confirmed and registration.status in (
        "confirmed",
        "attended",
    ):
        return messages.SUCCESS, _("Payment completed successfully!")
    if failed:
        return messages.WARNING, _(
            "We could not reach our payment provider. Your booking has not "
            "changed. Please try again in a few minutes."
        )
    if status is not None and status.state == booking_status.PROCESSING:
        return messages.INFO, _("There is no payment confirmation yet.")
    if status is None and registration.status == "pending":
        return messages.WARNING, _(
            "The payment was not completed. You have not been charged."
        )
    # A case under review explains itself on the page.
    return None


@crush_login_required
@require_POST
def event_payment_check(request, event_id):
    result = check_payment(_registration(request, event_id))
    if result:
        messages.add_message(request, *result)
    return redirect("crush_lu:event_detail", event_id=event_id)


@crush_login_required
@require_POST
def event_confirmation_resend(request, event_id):
    from .email_helpers import can_send_email, send_event_registration_confirmation

    registration = _registration(request, event_id)
    back = redirect("crush_lu:event_detail", event_id=event_id)
    event = registration.event
    if (
        registration.status not in ("confirmed", "attended")
        or event.is_cancelled
        or event.end_time <= timezone.now()
    ):
        messages.error(request, _("There is no confirmation to send for this event."))
        return back
    if not can_send_email(request.user, "event_seat_granted"):
        messages.warning(
            request,
            _(
                "You have unsubscribed from all our emails, so we cannot send "
                "it. Your ticket is on this page."
            ),
        )
        return back

    key = f"booking-confirmation-resend:{registration.pk}"
    cache.add(key, 0, DAY_SECONDS)
    try:
        count = cache.incr(key)
    except ValueError:
        # Expired between the two calls, or the cache is down.
        count = 1
    if count is not None and count > RESENDS_PER_DAY:
        messages.info(
            request,
            _(
                "We have already sent it several times today. Please check your "
                "spam folder, or contact us."
            ),
        )
        return back
    try:
        sent = send_event_registration_confirmation(registration, request)
    except Exception:  # noqa: BLE001 - a mail outage is an answer, not a 500
        logger.exception(
            "Confirmation resend failed for registration %s", registration.pk
        )
        sent = 0
    if sent:
        messages.success(
            request, _("Confirmation sent. It can take a few minutes to arrive.")
        )
    else:
        messages.error(
            request,
            _(
                "We could not send the email right now. Your place is still "
                "confirmed. Please try again later."
            ),
        )
    return back
