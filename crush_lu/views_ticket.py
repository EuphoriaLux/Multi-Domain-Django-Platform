"""
Web ticket page for event QR check-in.

Provides a dedicated ticket page at /events/{id}/ticket/ showing a QR code
that coaches scan at the door. This is the primary check-in mechanism and
works independently of Google Wallet.
"""

import logging

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from django.core.signing import Signer
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from .decorators import crush_login_required
from .models import EventRegistration, MeetupEvent
from .models.events import SEAT_HOLDING_STATUSES
from .qr_utils import generate_qr_code_svg
from .services import cache_access

logger = logging.getLogger(__name__)


def _generate_checkin_token(registration):
    """
    Generate a signed check-in token for a registration.

    The token encodes registration_id:event_id and is signed with Django's
    SECRET_KEY via Signer. Stored on the registration for reuse.
    """
    if registration.checkin_token:
        return registration.checkin_token

    signer = Signer()
    token = signer.sign(f"{registration.id}:{registration.event_id}")
    registration.checkin_token = token
    registration.save(update_fields=["checkin_token"])
    return token


def build_checkin_url(request, registration):
    """The signed URL a coach scans at the door (language-neutral)."""
    token = _generate_checkin_token(registration)
    return request.build_absolute_uri(f"/api/events/checkin/{registration.id}/{token}/")


def quiz_table_number(event, user):
    """The quiz table this attendee was seated at, or None."""
    from crush_lu.models.quiz import QuizTableMembership

    membership = (
        QuizTableMembership.objects.filter(table__quiz__event=event, user=user)
        .select_related("table")
        .first()
    )
    return membership.table.table_number if membership else None


@crush_login_required
def event_ticket(request, event_id):
    """
    Display event ticket page with QR code for check-in.

    The QR code contains a signed check-in URL that coaches scan at the door.
    Only accessible by the registration owner holding a seat.

    "pending" (Pending Payment) is included deliberately: payment is still taken
    out of band for most attendees (bank transfer, cash at the door), so gating
    the ticket on SumUp would turn away everyone who paid another way. The door
    admits the seat; settling the money is a separate concern.
    """
    event = get_object_or_404(MeetupEvent, id=event_id)
    if (
        event.event_type == "crush_cache"
        and not event.is_published
        and cache_access.production_scope()
    ):
        raise Http404

    registration = EventRegistration.objects.filter(
        event=event,
        user=request.user,
        status__in=SEAT_HOLDING_STATUSES,
    ).first()

    if not registration:
        raise Http404("No confirmed registration found for this event.")

    checkin_url = build_checkin_url(request, registration)

    # Check if already checked in
    already_checked_in = (
        registration.status == "attended" or registration.checked_in_at is not None
    )

    # Get display name (privacy-aware)
    try:
        profile = request.user.crushprofile
        display_name = profile.display_name
    except Exception:
        display_name = _("Attendee")

    # Check if Google Wallet event tickets are enabled
    wallet_enabled = getattr(settings, "WALLET_GOOGLE_EVENT_TICKET_ENABLED", True)

    # Check if Apple Wallet is configured
    from .views_wallet import _is_apple_wallet_configured

    apple_wallet_enabled = _is_apple_wallet_configured()
    apple_wallet_url = (
        f"/wallet/apple/event-ticket/{registration.id}/pass/"
        if apple_wallet_enabled
        else ""
    )

    # Event Lobby CTA — the ticket is what a checked-in guest is holding at
    # the venue, so it's the natural moment to route them into the lobby (or
    # its onboarding CTA). Disclosure rules live in services.event_lobby.
    lobby_cta_state = None
    if registration.status == "attended":
        from .services.event_lobby import lobby_cta

        lobby_cta_state = lobby_cta(request.user, event, registration=registration)

    # Quiz table assignment (show table number after check-in)
    table_number = None
    if already_checked_in:
        try:
            table_number = quiz_table_number(event, request.user)
        except Exception:
            pass

    # The QR is drawn here, not in the browser: the ticket used to load a
    # jsDelivr script and paint a canvas, which left a blank box whenever the
    # CDN was unreachable -- at a venue door, or offline from the service
    # worker's cache. Same checkin_url as before, so coach scanning is
    # unaffected (the Wallet passes encode this identical URL too). Pure
    # geometry -- the URL never appears as text -- so the template marks it safe.
    checkin_qr_svg = generate_qr_code_svg(checkin_url)

    # Human-readable reference under the QR: the same "#<registration id>"
    # the door printer puts on the attendee's badge (services/ticket_printer.py).
    ticket_number = f"#{registration.id}"

    # An "attended" seat still has payment_confirmed=False when the door
    # takes payment out of band (see the docstring above), and the ticket is
    # reachable for that status by design. But create_sumup_event_checkout
    # only accepts "pending"/"confirmed" registrations on a non-cancelled
    # event, so the "Pay now" strip below must not offer a retry the
    # endpoint will refuse for an attended (or otherwise non-payable) seat
    # (Codex finding, UX Wave 3 · WP8 follow-up).
    from crush_lu.services.event_payments import registration_is_payable

    context = {
        "event": event,
        "crush_cache_enabled": cache_access.show_entry(request, event, registration),
        "registration": registration,
        "registration_payable": registration_is_payable(registration, event),
        "checkin_url": checkin_url,
        "checkin_qr_svg": checkin_qr_svg,
        "ticket_number": ticket_number,
        "display_name": display_name,
        "already_checked_in": already_checked_in,
        "table_number": table_number,
        "wallet_enabled": wallet_enabled,
        "apple_wallet_enabled": apple_wallet_enabled,
        "apple_wallet_url": apple_wallet_url,
        "lobby_cta": lobby_cta_state,
    }

    return render(request, "crush_lu/event_ticket.html", context)


def compatibility_explainer(request):
    """
    Retired page: permanently redirect to How It Works.

    It explained a weighted "Chemistry Potential" / "Room Chemistry" score
    (passions, vibe, demographics, languages) that was never computed -- the
    ticket's percentage was derived from the registration id. The URL name
    stays registered so old links and bookmarks still land somewhere honest.
    """
    return redirect("crush_lu:how_it_works", permanent=True)
