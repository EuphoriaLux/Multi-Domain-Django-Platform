"""The start page of the member app: the website's dashboard, its bell and the
two pages behind them (the verification call and "another coach").

What needs the member is a list of cards: a sentence and what they can do about
it. An action either opens a crush.lu ``path`` (the app's own screen where it has
one) or is a ``send``: an address of this API that takes an empty POST. That way
a new card needs no new version of the app.

Texts are the dashboard's; ``test_member_app_home`` compares the two. Left out
here: getting verified in detail (Crush ID has it), Premium and support.
"""

import logging
from zoneinfo import ZoneInfo

from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format, localize
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import Truncator
from django.utils.timesince import timesince
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from .api_member_app import _error, _refused, member_get, member_post
from .decorators import ratelimit
from .ios_app_utils import (
    is_ios_native_request,
    premium_active_here,
    premium_hidden,
)
from .models import CoachChangeRequest, CrushProfile, Notification

logger = logging.getLogger(__name__)

LUXEMBOURG = ZoneInfo("Europe/Luxembourg")


def _open(button, path):
    return {"button": str(button), "path": path}


def _send(button, name, *args):
    return {"button": str(button), "send": reverse(name, args=args)}


def _card(key, title, text="", tone="info", actions=()):
    return {
        "key": key,
        "title": str(title),
        "text": str(text),
        "tone": tone,
        "actions": list(actions),
    }


# --------------------------------------------------------------------------
# What needs the member
# --------------------------------------------------------------------------


def _practice_card(request):
    """``includes/practice_banner.html``: a coach plays a member (test server only)."""
    from .context_processors import crush_user_context, playground_context

    shown = playground_context(request)
    if not shown.get("playground_practice_mode"):
        return None
    actions = []
    if shown["playground_can_go_back"]:
        back = "playground/back-to-coach/"
        actions.append(_send(_("Back to coach"), "api_app_screens", back))
        if crush_user_context(request)["crush_cache_enabled"]:
            hunts = reverse("crush_lu:cache_rehearsal")
            actions.append(_open(_("Crush Cache"), hunts))
    owner = shown["playground_practice_owner"]
    return _card(
        "practice",
        (
            _("Practice member of %(name)s") % {"name": owner}
            if owner
            else _("Practice member")
        ),
        _("nothing here is real"),
        "warning",
        actions,
    )


def _recovery_cards(user):
    """A payment that arrived and could not be used."""
    from .services.premium_recovery import member_notice
    from .views_premium import open_recovery_case

    case = open_recovery_case(user)
    if case:
        yield _card(
            "payment_recovery",
            _("We are checking your payment"),
            member_notice(case.payment),
            "warning",
        )


def _account_cards(request, profile):
    from .views import _swipe_campaign_banner

    if profile.is_on_break:
        yield _card(
            "break",
            _(
                "You're taking a break — hidden from events, Connect matching and "
                "marketing."
            ),
            tone="warning",
            actions=[_send(_("Resume"), "api_app_resume")],
        )
    campaign = _swipe_campaign_banner(request.user)
    if campaign:
        end = date_format(timezone.localtime(campaign.ends_at), "MONTH_DAY_FORMAT")
        yield _card(
            "swipes",
            _("Say yes or no to the people from your past events, until %(end)s.")
            % {"end": end},
            actions=[_open(_("My Crush"), reverse("crush_lu:past_event_swipes"))],
        )
    # Before that, the phone number is part of signing up.
    if not profile.phone_verified and profile.verification_status != "incomplete":
        yield _card(
            "phone",
            _("Phone verification required!"),
            _("Please verify your phone number to access all features."),
            "warning",
            [_open(_("Verify Now"), reverse("crush_lu:onboarding_phone"))],
        )


def call_card(invite):
    """``partials/_member_call_invite.html`` in short."""
    if invite is None or invite.state in ("cancelled", "past"):
        return None
    call = _call_json(invite)
    actions = []
    # Nothing to do while the coach looks for new times.
    if invite.state != "requested":
        button = (
            _("Choose a time") if invite.state == "offered" else _("View call details")
        )
        actions.append(_open(button, reverse("crush_lu:verification_call_invite")))
    return _card(
        "call",
        call["title"],
        "\n".join(text for text in (call["with"], call["when"]) if text),
        "success" if invite.state == "booked" else "info",
        actions,
    )


def _verification_card(user, profile):
    """The next step to being verified, as Crush ID words it."""
    from .views_crush_id import _next_step, verification_level

    if profile.is_approved or profile.verification_status == "incomplete":
        return None
    title, text, path, button = _next_step(
        user, profile, verification_level(user, profile)
    )
    return _card("verify", title, text, actions=[_open(button, path)])


def _welcome_card(request, profile, coach):
    """``partials/_approval_celebration_hero.html``."""
    from .services.public_verification import met_in_person_evidence
    from .views import _build_dashboard_verifier, approval_welcome_due

    if not approval_welcome_due(request, profile):
        return None
    evidence = met_in_person_evidence(profile)
    verifier = _build_dashboard_verifier(
        profile,
        coach,
        premium_active_here(request, profile),
        met_coach=evidence.checkin_scanned_by_coach if evidence else None,
    )
    name = request.user.first_name or profile.display_name
    return _card(
        "welcome",
        _("Welcome in, %(name)s — your profile is officially live!") % {"name": name},
        (
            _(
                "Coach %(coach_name)s verified your profile and framed your photos so "
                "you make a genuine, confident first impression across events and "
                "Crush Connect."
            )
            % {"coach_name": verifier["name"]}
            if verifier
            else _(
                "Your identity is verified and your profile is ready. Putting "
                "yourself out there for real-life connections takes courage — we "
                "are thrilled to have you in our community."
            )
        ),
        "success",
        [
            _open(_("Explore Upcoming Events"), reverse("crush_lu:event_list")),
            _open(_("Edit My Profile"), reverse("crush_lu:edit_profile")),
            _send(_("Got it"), "api_app_welcome_seen"),
        ],
    )


def _requests_card(user):
    """Who asked is left to "My matches": the app keeps this page on the phone."""
    from .views_connections import connections_of

    _sent, received, _active = connections_of(user)
    count = received.count()
    if not count:
        return None
    return _card(
        "requests",
        ngettext(
            "%(requests)s new connection request",
            "%(requests)s new connection requests",
            count,
        )
        % {"requests": count},
        actions=[_open(_("View all requests"), reverse("crush_lu:my_connections"))],
    )


def _payment_cards(registrations, statuses):
    from .services import booking_status
    from .services.attendance_check import awaits_attendance_answer
    from .services.event_payments import online_payments_paused

    at_door = online_payments_paused()
    for registration in registrations:
        status = statuses.get(registration.pk)
        # With the money here or on its way there is nothing to do.
        if registration.status != "pending" or getattr(status, "state", None) in (
            booking_status.REVIEW,
            booking_status.PROCESSING,
        ):
            continue
        event = registration.event
        page = reverse("crush_lu:event_detail", args=[event.pk])
        if awaits_attendance_answer(registration):
            actions = [
                _send(_("Yes, I'm coming"), "api_app_coming", event.pk),
                _open(
                    _("I can't come — release my seat"),
                    reverse("crush_lu:event_cancel", args=[event.pk]),
                ),
            ]
        else:
            actions = [_open(_("View Details") if at_door else _("Pay now"), page)]
        yield _card(
            "payment",
            f"{_('Payment due')} · {event.title}",
            (
                _("Your seat is held. Pay €%(amount)s in cash at the door.")
                % {"amount": localize(event.registration_fee)}
                if at_door
                else _("Your seat is held until payment is settled.")
            ),
            "warning",
            actions,
        )


def _cards(request, data, coach, upcoming, statuses):
    """In the order of ``dashboard.html``."""
    from .services.call_invites import member_invite

    user, profile = request.user, data.profile
    yield _practice_card(request)
    yield from _recovery_cards(user)
    if profile is not None:
        yield from _account_cards(request, profile)
        if data.submission:
            yield call_card(member_invite(user, submission=data.submission))
        yield _verification_card(user, profile)
        yield _welcome_card(request, profile, coach)
        yield _requests_card(user)
    yield from _payment_cards(upcoming, statuses)


# --------------------------------------------------------------------------
# Where the member stands
# --------------------------------------------------------------------------


def _connect_card(request, profile):
    """``partials/_connect_status_strip.html``: what the member can do in Crush
    Connect right now."""
    from .connect_phase import cycle_access_open
    from .luxid import get_luxid_connect_url
    from .services.connect_verification import has_valid_video_admission
    from .services.public_verification import met_in_person_evidence
    from .templatetags.crush_connect_tags import crush_connect_visible

    if profile.verification_status != "verified" or premium_active_here(
        request, profile
    ):
        return None
    user = request.user
    membership = getattr(user, "crush_connect_membership", None)

    def card(title, text, tone, *actions):
        return _card("connect", title, text, tone, actions)

    if membership and membership.excluded_by_coach:
        return None
    if membership and membership.is_paused:
        return card(
            _("Crush Connect is paused"),
            _(
                "You are hidden from new Connect activity. Your profile and existing "
                "chats are preserved."
            ),
            "info",
            _open(_("Review or reactivate"), reverse("crush_lu:crush_connect_hub")),
        )
    if not profile.is_connect_identity_verified:
        luxid = None if profile.has_luxid_connected else get_luxid_connect_url(request)
        return card(
            _("Get verified to join Crush Connect"),
            _(
                "Everyone in Connect has a verified profile. Link your LuxID, or "
                "check in with a Crush Coach at an event — a coach check-in also "
                "opens the full Connect Week and earns the gold “Met in person” "
                "badge."
            ),
            "info",
            *([_open(_("Connect LuxID"), luxid)] if luxid else []),
            _open(_("See events"), reverse("crush_lu:event_list")),
        )
    if not crush_connect_visible(user):
        return None

    week_open = cycle_access_open(user)
    if not (membership and membership.is_onboarded):
        onboarding = reverse("crush_lu:crush_connect_onboarding")
        if week_open:
            return card(
                _("Your Connect Week is waiting"),
                _(
                    "The full Connect Week is open to you: two profiles a day for "
                    "five days, then one request to the person you'd most like to "
                    "meet. Opt in free — you choose what you share."
                ),
                "info",
                _open(_("Start my Connect Week"), onboarding),
            )
        return card(
            _("You're not in Crush Connect yet"),
            _(
                "Opt in free to become visible in the Mix: members can ask to meet "
                "you, and you decide who to answer. You choose what you share."
            ),
            "info",
            _open(_("Join the Mix"), onboarding),
        )

    questions = reverse("crush_lu:crush_connect_profile_edit") + "?section=questions"
    if not membership.photo_share_consent:
        return card(
            _("Almost in Crush Connect"),
            _(
                "Photo sharing is off, so nobody can see you yet. Turn it on to "
                "appear in Connect."
            ),
            "warning",
            _open(_("Turn on photo sharing"), questions),
        )
    if week_open and not membership.has_gate_questions:
        return card(
            _("Your three Connect questions"),
            _(
                "Pick 3 yes/no questions about you. Members who get your profile "
                "guess your answers. Without them, your profile isn't shown in "
                "Connect Week."
            ),
            "warning",
            _open(_("Choose my questions"), questions),
        )
    if week_open:
        why = ""
        if met_in_person_evidence(profile):
            why = _("A Crush Coach met you at an event.")
        elif not profile.has_attended_event and has_valid_video_admission(user):
            why = _("Your video verification opens Connect Week.")
        text = _(
            "Two new profiles a day for five days, then 24 hours to choose the one "
            "person you ask to meet."
        )
        return card(
            _("Your Connect Week is open"),
            f"{why} {text}".strip(),
            "success",
            _open(_("Open my Connect Week"), reverse("crush_lu:connect_week_home")),
        )
    return card(
        _("You're in the Mix"),
        _(
            "Members can see you and ask to meet you — you decide who to answer. "
            "Check in with a coach at a Crush.lu event to also browse two profiles "
            "a day yourself."
        ),
        "success",
        _open(_("My requests"), reverse("crush_lu:connect_week_inbox")),
        _open(_("View my status"), reverse("crush_lu:crush_connect_catalogue_status")),
    )


def _stats_json(data, upcoming):
    """The three numbers, once they say more than the next event does."""
    attended, matches = data.registration_counts["attended"], data.connection_count
    if data.profile.verification_status != "verified" or not (
        attended or matches or len(upcoming) > 1
    ):
        return []
    events = reverse("crush_lu:my_events")
    connections = reverse("crush_lu:my_connections")
    return [
        {"count": count, "label": label, "path": path}
        for count, label, path in (
            (len(upcoming), _("Upcoming"), events),
            (attended, _("Attended"), events),
            (matches, pgettext("member connections nav", "Matches"), connections),
        )
    ]


def _coach_text(request, profile, coach, *, met):
    if premium_active_here(request, profile):
        return _(
            "Your personal coach is here to help you get the most out of Crush.lu. "
            "Event preparation, dating advice, and more — don't hesitate to reach "
            "out!"
        )
    if premium_hidden(request):
        return (
            _(
                "This coach welcomed you at an event and is your contact for "
                "questions about Crush.lu."
            )
            if met
            else _("This coach is your contact for questions about Crush.lu.")
        )
    return (
        _(
            "This coach welcomed you at an event and is your contact for questions "
            "about Crush.lu. Personal coaching is part of Premium."
        )
        if met
        else _(
            "This coach is your contact for questions about Crush.lu. Personal "
            "coaching is part of Premium."
        )
    )


def _whatsapp_json(user, coach):
    """``partials/_premium_coach_whatsapp.html``."""
    from .services.premium_coach_contact import premium_coach_whatsapp

    link = premium_coach_whatsapp(user)
    if link is None or link.coach_id != coach.pk:
        return None
    name = {"name": link.coach_name}
    return {
        "button": _("Message %(name)s on WhatsApp") % name,
        "text": (
            _("Goes to the Crush.lu team, who pass it on to %(name)s.") % name
            if link.via_team
            else _("Your coach answers from Crush.lu, usually within a day.")
        ),
        "url": link.url,
    }


def _coach_photo(request, coach):
    if not coach.photo:
        return None
    path = reverse("crush_lu:serve_coach_photo", args=[coach.pk])
    return request.build_absolute_uri(path)


def coach_facts(request, coach):
    """Who a coach is, in a list of coaches."""
    return {
        "name": coach.user.first_name or coach.user.username,
        "photoUrl": _coach_photo(request, coach),
        "languages": [
            f"{language['flag']} {language['name']}".strip()
            for language in coach.get_spoken_languages_display or []
        ],
        "skills": coach.specializations or "",
        "bio": coach.bio or "",
    }


def _coach_json(request, profile, coach):
    """The dashboard's card "Your Crush Coach"."""
    from .services.public_verification import met_in_person_evidence

    if coach is None:
        return None
    is_premium = premium_active_here(request, profile)
    evidence = met_in_person_evidence(profile)
    met = bool(evidence and evidence.checkin_scanned_by_coach_id == coach.pk)
    return {
        **coach_facts(request, coach),
        "title": (
            _("The coach who met you")
            if met and not is_premium
            else _("Your Crush Coach")
        ),
        "skills": "",  # The dashboard does not name them.
        "bio": Truncator(coach.bio or "").words(30),
        "text": _coach_text(request, profile, coach, met=met),
        "contact": _("Contact Coach"),
        "email": coach.user.email,
        "whatsapp": _whatsapp_json(request.user, coach) if is_premium else None,
        "change": _open(
            _("Ask for a different coach"), reverse("crush_lu:coach_change_request")
        ),
    }


def membership_json(request, profile):
    """The dashboard's "Membership Card"."""
    from .models import ReferralCode
    from .referrals import build_referral_url
    from .views_wallet import _is_apple_wallet_configured, _is_google_wallet_configured

    is_ios = is_ios_native_request(request)
    referral = ReferralCode.get_or_create_for_profile(profile)
    return {
        "title": _("Membership Card"),
        "text": _(
            "Save your Crush.lu card to your mobile wallet and share your referral "
            "link."
        ),
        "badge": _("Community Supporter") if profile.is_community_supporter else None,
        "wallet": (
            {"button": _("Add to Google Wallet"), "send": reverse("api_app_wallet")}
            if not is_ios and _is_google_wallet_configured()
            else None
        ),
        "applePass": (
            {"button": _("Add to Apple Wallet"), "path": reverse("wallet_apple_pass")}
            if is_ios and _is_apple_wallet_configured()
            else None
        ),
        "referral": {
            "button": _("Share Referral Link"),
            "text": _("Join me on Crush.lu"),
            "url": build_referral_url(referral.code, request=request),
        },
    }


def _links_json(request):
    """What the dashboard and the website's menu lead to besides the tabs."""
    from .api_member_app_screens import link

    premium = link(
        _("Crush.lu Premium"),
        reverse("crush_lu:premium_overview"),
        _("Ticket + your personal coach + the community."),
        "star",
    )
    rewards = link(
        _("Membership"),
        reverse("crush_lu:membership"),
        _("Reward Levels"),
        "gift",
    )
    return [rewards] if premium_hidden(request) else [premium, rewards]


def dashboard_json(request, upcoming, statuses):
    """What ``home`` adds to the next event and the evenings."""
    from .services.member_context import member_context_data
    from .views import contact_coach

    data = member_context_data(request)
    profile = data.profile
    coach = contact_coach(profile, data.submission) if profile else None
    return {
        "cards": [
            card for card in _cards(request, data, coach, upcoming, statuses) if card
        ],
        "connect": _connect_card(request, profile) if profile else None,
        "stats": _stats_json(data, upcoming) if profile else [],
        "coach": _coach_json(request, profile, coach) if profile else None,
        "membership": membership_json(request, profile) if profile else None,
        "links": _links_json(request) if profile else [],
    }


@member_post
def resume(request, data):
    """The break is over."""
    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile is None or not profile.is_on_break:
        return JsonResponse({"message": None})
    profile.resume_from_break()
    return JsonResponse({"message": _("Welcome back! Your profile is visible again.")})


@member_post
def welcome_seen(request, data):
    from .views import put_away_approval_welcome

    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile is not None:
        put_away_approval_welcome(request, profile)
    return JsonResponse({"message": None})


@member_post
@ratelimit(key="user", rate="30/h", method="POST")
def wallet(request, data):
    """The address that puts the membership card into Google Wallet."""
    from .views_wallet import _is_google_wallet_configured
    from .wallet import build_google_wallet_jwt

    failed = _refused("wallet", _("Failed to generate wallet pass. Please try again."))
    profile = CrushProfile.objects.filter(user=request.user).first()
    if profile is None or not _is_google_wallet_configured():
        return failed
    try:
        token = build_google_wallet_jwt(profile, request=request)
    except Exception:
        logger.exception("Google Wallet card for user %s failed", request.user.pk)
        return failed
    return JsonResponse({"url": f"https://pay.google.com/gp/v/save/{token}"})


# --------------------------------------------------------------------------
# The bell
# --------------------------------------------------------------------------


def _own_path(request, url):
    """A link of crush.lu as a path; None for anything else."""
    host = request.get_host()
    if not url or not url_has_allowed_host_and_scheme(url, allowed_hosts={host}):
        return None
    path = url.split(host, 1)[1] if "://" in url or url.startswith("//") else url
    return path if path.startswith("/") else None


@member_get
def notifications(request):
    from .views_notifications import latest_notifications

    return JsonResponse(
        {
            "unread": Notification.unread_count_for(request.user),
            "items": [
                {
                    "id": item.pk,
                    "title": item.title,
                    "body": Truncator(item.body).words(25),
                    "path": _own_path(request, item.link_url),
                    "isUnread": item.is_unread,
                    "at": item.created_at.isoformat(),
                }
                for item in latest_notifications(request.user)
            ],
        }
    )


@member_post
def notification_read(request, data, notification_id):
    from .views_notifications import mark_read

    if mark_read(request.user, notification_id) is None:
        return _error("not_found", 404)
    return JsonResponse({"unread": Notification.unread_count_for(request.user)})


@member_post
def notifications_read(request, data):
    from .views_notifications import mark_all_read

    mark_all_read(request.user)
    return JsonResponse({"unread": 0})


# --------------------------------------------------------------------------
# The verification call
# --------------------------------------------------------------------------


def _clock(moment, style):
    return date_format(timezone.localtime(moment, LUXEMBOURG), style)


def _call_json(invite):
    """``partials/_member_call_invite.html``."""
    from .services.call_invites import available_choices

    state = invite.state if invite else None
    titles = {
        "booked": _("Verification call confirmed"),
        "offered": _("Choose a time for your verification call"),
        "requested": _("New times requested"),
        "cancelled": _("Verification call cancelled"),
    }
    how = _("Your coach will call your verified phone number. Allow 15 minutes.")
    choices = available_choices(invite) if invite else []
    texts = {
        "booked": how,
        "offered": how if choices else _("These times are no longer available."),
        "expired": _("These times are no longer available."),
        "requested": _("Your coach will suggest new times."),
        "cancelled": _("Your coach cancelled the proposed or scheduled call."),
        "past": _("Call time has passed"),
        None: _("There is no current invitation."),
    }
    when = None
    if state == "booked":
        slot = invite.slot
        hours = f"{_clock(slot.start_at, 'H:i')} – {_clock(slot.end_at, 'H:i')}"
        when = f"{_clock(slot.start_at, 'l j F Y')}\n{hours}"
    other_times = None
    if state in ("offered", "expired"):
        other_times = _("Ask for other times")
    elif state == "booked" and invite.slot.start_at > timezone.now():
        other_times = _("Cancel this call and request new times")
    return {
        "title": titles.get(state, _("Verification call")),
        "with": (
            f"{invite.coach.user.first_name} · 15 min · {_('Luxembourg time')}"
            if invite
            else None
        ),
        "when": when,
        "text": texts[state],
        "choices": [
            {
                "value": str(index),
                "day": _clock(start, "l j F"),
                "time": _clock(start, "H:i"),
            }
            for index, start in choices
        ],
        "confirm": _("Confirm this time"),
        "otherTimes": other_times,
        "isBooked": state == "booked",
        # Sent back with the answer: an invitation that changed is shown first.
        "revision": str(invite.revision) if invite else "",
    }


def call(request):
    return (_answer_call if request.method == "POST" else _show_call)(request)


@member_get
def _show_call(request):
    from .services.call_invites import member_invite

    return JsonResponse(_call_json(member_invite(request.user)))


@member_post
@ratelimit(key="user", rate="20/h", method="POST")
def _answer_call(request, data):
    """``{"action": "book", "choice": "1", "revision": …}`` or ``"request"``."""
    from .services.call_invites import member_invite
    from .views_call_invites import submit_invite

    invite = member_invite(request.user)
    if invite is None:
        return _refused("no_call", _("There is no current invitation."))
    answer = {key: str(data.get(key, "")) for key in ("action", "choice", "revision")}
    done, error = submit_invite(
        request,
        invite.coach,
        invite.submission.profile_id,
        by_coach=False,
        data=answer,
    )
    if error is not None:
        return _refused("changed", error.messages[0])
    return JsonResponse({"message": str(done)})


# --------------------------------------------------------------------------
# Another coach
# --------------------------------------------------------------------------


def coach_change(request):
    return (_ask_for_coach if request.method == "POST" else _show_coach_change)(request)


def _coach_of(user):
    from .views_coach_change import member_coach

    profile = CrushProfile.objects.filter(user=user).first()
    return member_coach(profile) if profile else None


@member_get
def _show_coach_change(request):
    from .views_coach_change import open_coach_change

    coach = _coach_of(request.user)
    if coach is None:
        return _refused("no_coach", _("You don't have a coach yet."))
    waiting = open_coach_change(request.user)
    return JsonResponse(
        {
            "title": _("Ask for a different coach"),
            "text": _(
                "Your coach is %(name)s. If it doesn't feel right, tell us and the "
                "Crush.lu team will pick someone else for you. This is free."
            )
            % {"name": coach.user.first_name},
            "waiting": waiting
            and {
                "title": _("Your request is with the team"),
                "text": _(
                    "Sent %(d)s ago. We'll let you know when you have a new coach."
                )
                % {"d": timesince(waiting.created_at)},
            },
            "question": _("What happened?"),
            "reasons": [
                {"value": value, "label": str(label)}
                for value, label in CoachChangeRequest.REASON_CHOICES
            ],
            "note": _("Anything you want us to know (optional)"),
            "noteHelp": _(
                "Only the Crush.lu team reads this. Your coach doesn't see it."
            ),
            "submit": _("Send request"),
        }
    )


@member_post
@ratelimit(key="user", rate="10/h", method="POST")
def _ask_for_coach(request, data):
    """``{"reason": "language", "note": "…"}``. One request at a time."""
    from .views_coach_change import ask_for_another_coach, open_coach_change

    coach = _coach_of(request.user)
    if coach is None:
        return _refused("no_coach", _("You don't have a coach yet."))
    if open_coach_change(request.user):
        return _refused("waiting", _("Your request is with the team"))
    reason, note = data.get("reason"), data.get("note") or ""
    if not isinstance(reason, str) or not isinstance(note, str):
        return _error("invalid_request", 400)
    thanks, error = ask_for_another_coach(request.user, coach, reason, note)
    if error:
        return _refused("reason", error)
    return JsonResponse({"message": thanks})
