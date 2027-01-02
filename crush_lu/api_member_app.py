"""JSON API of the member app (Flutter, ``mobile/app``): ``/api/app/v1/``.

The app is an ordinary signed-in client. Sign-in happens in the system browser
(``/api/mobile/<platform>/auth/handoff/`` with a PKCE challenge); the code that
comes back is exchanged here for a normal Django session, which the app sends
as a cookie. That keeps one set of rules: bans, consent, staging testers,
password changes, activity and sliding expiry all come from the middleware that
serves the website, and the existing JSON routes and WebSockets accept the app
as they are.

The app shows no crush.lu pages. What it has no screen for opens in the phone's
browser, which gets its own session through ``web_session``.

Event rules are not restated here: visibility, seats and tickets come from the
functions the website uses.

Plan: https://claude.ai/artifact/2yAungP6NABcLsr5c8dZxG
"""

import json
import logging
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import logout
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import get_language, ngettext
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import app_sign_in, facebook_sign_in, native_staging
from .decorators import ratelimit
from .ios_app_utils import is_ios_native_request
from .middleware import BrowserAddressMiddleware
from .models import (
    CrushProfile,
    EventRegistration,
    IOSNativeAuthCode,
    MeetupEvent,
    Notification,
)
from .models.events import SEAT_HOLDING_STATUSES
from .native_auth import (
    _allowed_redirect_uris,
    _remember_client,
    complete_native_auth,
    disable_session_devices,
)

logger = logging.getLogger(__name__)

PLATFORMS = ("ios", "android")


def _error(code, status):
    return JsonResponse({"code": code}, status=status)


def member_app_api(view):
    """404 while the app API is switched off, errors as JSON, never cached."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not settings.MEMBER_APP_API_ENABLED:
            return _error("not_available", 404)
        try:
            return view(request, *args, **kwargs)
        except Http404:
            return _error("not_found", 404)

    return never_cache(wrapper)


def signed_in(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _error("signed_out", 401)
        return view(request, *args, **kwargs)

    return wrapper


def _json_object(request):
    """The JSON object in the body, or None. Forms are refused on purpose: a
    browser can post one cross-site without a CORS preflight."""
    if request.content_type != "application/json":
        return None
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def member_get(view):
    return member_app_api(signed_in(require_GET(view)))


def member_post(view):
    """A signed-in POST; the view gets the JSON object as ``data``."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        data = _json_object(request)
        if data is None:
            return _error("invalid_request", 400)
        return view(request, data, *args, **kwargs)

    return member_app_api(signed_in(require_POST(wrapper)))


def _open_page(path, text=""):
    return JsonResponse(
        {"code": "open_page", "path": path, "message": str(text)}, status=409
    )


def _refused(code, text):
    return JsonResponse({"code": code, "message": str(text)}, status=409)


# --------------------------------------------------------------------------
# Config and sign-in
# --------------------------------------------------------------------------


def _store_url(request):
    """Where this phone gets a newer version, or "". Testers get an invitation."""
    if native_staging.enabled():
        return ""
    if is_ios_native_request(request, include_source=False):
        return settings.IOS_APP_STORE_URL
    return (
        "https://play.google.com/store/apps/details?"
        f"{urlencode({'id': settings.ANDROID_APP_PACKAGE})}"
    )


@member_app_api
@require_GET
def config(request):
    return JsonResponse(
        {
            "minSupportedVersion": settings.MEMBER_APP_MIN_SUPPORTED_VERSION,
            "storeUrl": _store_url(request),
            "facebook": facebook_sign_in.app_config(request),
            "signInWith": app_sign_in.names(request),
        }
    )


# What a crash report says, and how much of it is kept.
CRASH_REPORT = {
    "error": 100,
    "message": 300,
    "stack": 4000,
    "version": 40,
    "system": 100,
}


@member_app_api
@csrf_exempt  # The app can fail before anybody has signed in. It changes nothing.
@require_POST
@ratelimit(key="ip", rate="20/15m", method="POST")
def crash(request):
    """Something in the app failed. The report goes into the server's log. It names
    the place in the app's code, not the member (``lib/src/crash_reports.dart``)."""
    data = _json_object(request)
    if data is None or not isinstance(data.get("error"), str):
        return _error("invalid_request", 400)
    report = {
        key: data[key][:length]
        for key, length in CRASH_REPORT.items()
        if isinstance(data.get(key), str)
    }
    report["platform"] = (
        "ios" if is_ios_native_request(request, include_source=False) else "android"
    )
    logger.warning("[APP-CRASH] %s", json.dumps(report))
    return JsonResponse({"ok": True})


def _coach_of(user):
    coach = getattr(user, "crushcoach", None)
    return coach if coach and coach.is_active else None


def _member_json(user):
    profile = CrushProfile.objects.filter(user=user).first()
    return {
        # Their dashboard takes the place of the first tab, as on the website.
        "isCoach": _coach_of(user) is not None,
        "firstName": user.first_name,
        "displayName": profile.display_name if profile else user.first_name,
        # None without a profile: the app then sends the member to the website
        # to finish signing up.
        "verificationStatus": profile.verification_status if profile else None,
    }


def _welcome(request):
    request.session.set_expiry(settings.MEMBER_APP_SESSION_AGE)
    get_token(request)  # Sends the cookie the app echoes as X-CSRFToken.
    return JsonResponse({"member": _member_json(request.user)})


@member_app_api
@csrf_exempt  # No session yet; the body must be JSON and carry the PKCE verifier.
@require_POST
@ratelimit(key="ip", rate="60/15m", method="POST")
def exchange(request):
    """Trade the sign-in code and its PKCE verifier for a session cookie."""
    data = _json_object(request)
    if data is None:
        return _error("invalid_request", 400)
    platform, code = data.get("platform"), data.get("code")
    verifier = data.get("codeVerifier")
    if (
        platform not in PLATFORMS
        or not isinstance(code, str)
        or not isinstance(verifier, str)
        or not code
    ):
        return _error("invalid_request", 400)

    return complete_native_auth(
        request, platform, code, code_verifier=verifier, respond=_welcome
    )


@member_app_api
@csrf_exempt  # No session yet; the body must be JSON and carry Facebook's token.
@require_POST
@ratelimit(key="ip", rate="60/15m", method="POST")
def facebook(request):
    """Trade the token that the Facebook app gave our Android app for a session.

    "use_browser": Facebook vouches for somebody we can't sign in here, such as
    someone without an account, who has to see the terms first.
    """
    if facebook_sign_in.app_config(request) is None:
        return _error("not_available", 404)
    data = _json_object(request)
    token = data.get("accessToken") if data else None
    if not isinstance(token, str) or not token:
        return _error("invalid_request", 400)
    try:
        if not facebook_sign_in.sign_in_with_token(request, token):
            return _error("use_browser", 409)
    except ValidationError:
        return _error("refused", 400)
    _remember_client(request, "android")
    return _welcome(request)


@member_app_api
@require_POST
def sign_out(request):
    if request.user.is_authenticated:
        disable_session_devices(request, request.user)
    logout(request)
    return JsonResponse({"ok": True})


@member_post
def language(request, data):
    """The language that the member picked in the app: emails and alerts use it
    too, as after a pick on the website."""
    from .views_language import remember_language

    if data.get("language") not in dict(settings.LANGUAGES):
        return _error("invalid_request", 400)
    remember_language(request.user, data["language"])
    return JsonResponse({"ok": True})


@member_app_api
@signed_in
@require_POST
@ratelimit(key="user", rate="60/15m", method="POST")
def web_session(request):
    """A one-time URL that opens a crush.lu page signed in, in the phone's
    browser, which gets a session of its own."""
    data = _json_object(request)
    target = data.get("next") if data else None
    if (
        not isinstance(target, str)
        or not target.startswith("/")
        or not url_has_allowed_host_and_scheme(target, allowed_hosts=None)
    ):
        return _error("invalid_request", 400)

    platform = (
        "ios" if is_ios_native_request(request, include_source=False) else "android"
    )
    staging_app = native_staging.APPS[platform] if native_staging.enabled() else None
    if staging_app:
        redirect_uri = staging_app.callback
    else:
        redirect_uri = next(iter(_allowed_redirect_uris(platform)), "")
    code = IOSNativeAuthCode.issue(request.user, redirect_uri, request=request)
    if staging_app:
        staging_app.remember_coach_sign_in(request, code)
    path = f"/api/mobile/{platform}/auth/complete/{code}/"
    query = urlencode(
        {
            "redirect_uri": redirect_uri,
            "next": f"{BrowserAddressMiddleware.PREFIX}{target}",
        }
    )
    return JsonResponse({"url": request.build_absolute_uri(f"{path}?{query}")})


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------


def _availability(event, *, full):
    """What the booking button on the website would offer."""
    if not event.is_registration_accepting:
        return "closed"
    if event.uses_curated_registration:
        return "apply"
    return "waitlist" if full else "open"


def _status_json(registration):
    from .views_events import _LIST_CARD_STATUS_TONES

    tone, label = _LIST_CARD_STATUS_TONES.get(
        registration.status, ("info", registration.get_status_display())
    )
    return {"code": registration.status, "tone": tone, "label": str(label)}


def _spots_left(event, spots):
    """The count behind "Only N spots left", or None.

    ``spots`` is already None while an event is too empty to say so
    (``public_spots_left``); a big number is not urgent either, as on the
    website's event card.
    """
    if (
        spots is None
        or spots > 10
        or event.uses_curated_registration
        or not event.is_registration_accepting
    ):
        return None
    return spots


def _event_json(request, event, registration=None, *, full=None):
    from .templatetags.crush_price import price
    from .views_events import _EVENT_TYPE_FILTER_LABELS

    # Signed-out visitors learn the canton only, as on the website.
    exact = request.user.is_authenticated
    canton = event.canton or "Luxembourg"
    return {
        "id": event.pk,
        "title": event.title,
        "type": event.event_type,
        "typeLabel": str(
            _EVENT_TYPE_FILTER_LABELS.get(event.event_type, event.event_type)
        ),
        # With Luxembourg's offset: the app shows the time as written here,
        # wherever the phone is.
        "startsAt": timezone.localtime(event.date_time).isoformat(),
        "endsAt": timezone.localtime(event.end_time).isoformat(),
        "imageUrl": (
            request.build_absolute_uri(event.image.url) if event.image else None
        ),
        "place": {
            "name": event.location if exact else canton,
            "address": event.full_address if exact else None,
            "canton": canton,
        },
        # Formatted for the language; None for a free event.
        "price": (
            price(event.registration_fee) if event.registration_fee > 0 else None
        ),
        "isCancelled": event.is_cancelled,
        "availability": _availability(
            event, full=event.is_full if full is None else full
        ),
        "spotsLeft": _spots_left(event, event.public_spots_remaining),
        "booking": _status_json(registration) if registration else None,
        "webPath": reverse("crush_lu:event_detail", args=[event.pk]),
    }


def _registrations_by_event(user, events):
    if not user.is_authenticated or not events:
        return {}
    return {
        registration.event_id: registration
        for registration in EventRegistration.objects.filter(
            user=user, event__in=events
        ).exclude(status="cancelled")
    }


@member_app_api
@require_GET
def events(request):
    from .views_events import visible_upcoming_events

    upcoming = visible_upcoming_events(request, timezone.now())
    mine = _registrations_by_event(request.user, upcoming)
    return JsonResponse(
        {"items": [_event_json(request, e, mine.get(e.pk)) for e in upcoming]}
    )


def _visible_event(request, event_id):
    """``(event, registration)`` under the event page's access rules."""
    from .ios_app_utils import ios_cache_suppressed
    from .views_events import (
        COACHING_WORKSHOP,
        _user_has_private_event_invitation,
        can_join_coaching_workshops,
    )

    event = get_object_or_404(MeetupEvent, pk=event_id, is_published=True)
    registration = _registrations_by_event(request.user, [event]).get(event.pk)
    if registration is None and (
        (
            event.is_private_invitation
            and not _user_has_private_event_invitation(request.user, event)
        )
        or (
            event.event_type == COACHING_WORKSHOP
            and not can_join_coaching_workshops(request.user)
        )
        or (event.event_type == "crush_cache" and ios_cache_suppressed(request))
    ):
        raise Http404
    return event, registration


@member_app_api
@require_GET
def event_detail(request, event_id):
    from .api_member_app_booking import booking_json
    from .api_member_app_evening import evening_actions
    from .views_events import _event_share_url, _registration_outlook

    event, registration = _visible_event(request, event_id)
    profile = None
    if request.user.is_authenticated:
        profile = CrushProfile.objects.filter(user=request.user).first()
    pools, _pool, waitlisted, _reason, remaining = _registration_outlook(event, profile)
    data = _event_json(request, event, registration, full=waitlisted)
    # With places per gender one total would mislead, so the page shows none.
    data["spotsLeft"] = (
        None if pools else _spots_left(event, event.public_spots_left(remaining))
    )
    data.update(
        {
            "description": event.description,
            "minAge": event.min_age,
            "maxAge": event.max_age,
            "languages": [item["name"] for item in event.get_languages_display],
            "bookingClosesAt": timezone.localtime(
                event.registration_deadline
            ).isoformat(),
            # For versions of the app that book on the website's page.
            "bookPath": reverse("crush_lu:event_register", args=[event.pk]),
            "shareUrl": _event_share_url(request, profile, data["webPath"]),
            "hasTicket": _has_ticket(registration),
            # The lobby, the quiz, ... once the member is checked in.
            "evening": evening_actions(request, event, registration),
        }
    )
    if request.user.is_authenticated:
        data.update(booking_json(request, event, registration))
    return JsonResponse(data)


# --------------------------------------------------------------------------
# My bookings and tickets
# --------------------------------------------------------------------------


def _has_ticket(registration):
    return registration is not None and registration.status in SEAT_HOLDING_STATUSES


def _booking_json(request, registration, booking_status=None):
    """One booking. ``my_bookings`` adds what "My events" says about it."""
    return {
        "event": _event_json(request, registration.event, registration),
        "hasTicket": _has_ticket(registration),
        # "review", "processing", ... (services.booking_status) or None.
        "paymentState": getattr(booking_status, "state", None),
    }


def _my_registrations(user, now):
    """``(upcoming, past)`` as "My events" splits them."""
    registrations = [
        registration
        for registration in EventRegistration.objects.filter(
            user=user, event__is_published=True, event__is_cancelled=False
        )
        .exclude(status="cancelled")
        .select_related("event")
        .order_by("event__date_time")
    ]
    upcoming = [r for r in registrations if r.event.end_time >= now]
    past = [r for r in reversed(registrations) if r.event.end_time < now]
    return upcoming, past


def _past_json(request, registration, matches):
    """How it ended, who came of it, and what is left to do there."""
    from .api_member_app_evening import evening_actions

    event = registration.event
    attended = registration.status == "attended"
    data = _booking_json(request, registration)
    if attended:
        tone, label = "success", _("Attended")
    elif registration.status == "no_show":
        tone, label = "muted", _("Missed")
    elif registration.missed_out or registration.status == "not_selected":
        tone, label = "muted", _("No spot")
    else:
        tone, label = "muted", _("Past")
    data["event"]["booking"].update(tone=tone, label=label)
    actions = evening_actions(request, event, registration)
    if attended and not event.connections_open:
        # Closed for new answers, but the matches stay there.
        path = reverse("crush_lu:event_attendees", args=[event.pk])
        actions.append({"label": _("My connections"), "path": path})
    return {
        **data,
        "matches": (
            ngettext("%(counter)s mutual match", "%(counter)s mutual matches", matches)
            % {"counter": matches}
            if matches
            else None
        ),
        "actions": actions,
    }


@member_app_api
@signed_in
@require_GET
def my_bookings(request):
    from .api_member_app_booking import cancel_label
    from .api_member_app_evening import evening_actions
    from .api_member_app_matches import matches_path
    from .services import booking_status
    from .views_events import mutual_match_counts

    upcoming, past = _my_registrations(request.user, timezone.now())
    statuses = booking_status.statuses_for(upcoming)
    matches = mutual_match_counts(
        request.user, [r.event_id for r in past if r.status == "attended"]
    )
    return JsonResponse(
        {
            "upcoming": [
                {
                    **_booking_json(request, r, statuses.get(r.pk)),
                    "actions": evening_actions(request, r.event, r),
                    "cancel": cancel_label(r, r.event),
                }
                for r in upcoming
            ],
            "past": [_past_json(request, r, matches.get(r.event_id)) for r in past],
            "matchesPath": matches_path(request.user),
        }
    )


@member_app_api
@signed_in
@require_GET
def ticket(request, event_id):
    """What the ticket page shows. The app keeps it for use without a network."""
    from .api_member_app_booking import payment_json
    from .api_member_app_evening import evening_actions
    from .services import booking_status, cache_access
    from .services.event_payments import registration_is_payable
    from .views_ticket import build_checkin_url, quiz_table_number

    registration = (
        EventRegistration.objects.filter(
            event_id=event_id, user=request.user, status__in=SEAT_HOLDING_STATUSES
        )
        .select_related("event", "user")
        .first()
    )
    if registration is None:
        return _error("not_found", 404)
    event = registration.event
    if (
        event.event_type == "crush_cache"
        and not event.is_published
        and cache_access.production_scope()
    ):
        return _error("not_found", 404)

    checked_in = (
        registration.status == "attended" or registration.checked_in_at is not None
    )
    return JsonResponse(
        {
            "event": _event_json(request, event, registration),
            "number": f"#{registration.pk}",
            "name": _member_json(request.user)["displayName"],
            "checkinUrl": build_checkin_url(request, registration),
            "checkedIn": checked_in,
            "table": quiz_table_number(event, request.user) if checked_in else None,
            "evening": evening_actions(request, event, registration),
            "paymentDue": registration_is_payable(registration, event),
            "payment": payment_json(
                registration, event, booking_status.status_for(registration)
            ),
        }
    )


def _tabs(user):
    """The website's phone tabs and the pages above them. Which of them the app
    still opens as pages depends on its version."""
    from .templatetags.crush_connect_tags import (
        crush_connect_locked_url,
        crush_connect_nav_visible,
    )

    return {
        "connect": (
            reverse("crush_lu:crush_connect_hub")
            if crush_connect_nav_visible(user)
            else crush_connect_locked_url(user)
        ),
        "coaching": reverse("crush_lu:coaching"),
        "crushId": reverse("crush_lu:crush_id"),
        "notifications": reverse("crush_lu:notifications"),
        "dashboard": reverse("crush_lu:dashboard"),
    }


@member_app_api
@signed_in
@require_GET
def home(request):
    from .api_member_app_evening import evenings_json
    from .api_member_app_home import dashboard_json
    from .api_member_app_matches import matches_path
    from .services import booking_status
    from .services.connect_summary import connect_badge_count
    from .services.member_context import member_context_data
    from .services.verification_channel import assignment_count
    from .views import _verify_pending_luxid_member

    coach = _coach_of(request.user)
    member = member_context_data(request)
    if member.profile is not None:
        # Like the dashboard: a member who has linked LuxID need not wait.
        _verify_pending_luxid_member(request, member.profile, member.submission)
    upcoming, past = _my_registrations(request.user, timezone.now())
    next_booking = upcoming[:1]
    statuses = booking_status.statuses_for(upcoming)
    return JsonResponse(
        {
            "member": _member_json(request.user),
            "language": get_language(),
            "tabs": _tabs(request.user),
            "unreadNotifications": Notification.unread_count_for(request.user),
            # Requests to answer and unread chats, for the Connect tab.
            "connectBadge": connect_badge_count(request.user),
            "coachBadge": assignment_count(coach) if coach else 0,
            "nextBooking": next(
                (_booking_json(request, r, statuses.get(r.pk)) for r in next_booking),
                None,
            ),
            "matchesPath": matches_path(request.user),
            "evenings": evenings_json(request, [*reversed(upcoming), *past]),
            **dashboard_json(request, upcoming, statuses),
        }
    )
