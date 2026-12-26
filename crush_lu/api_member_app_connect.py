"""Crush Connect in the member app: ``/api/app/v1/connect/``.

The website's Connect pages as data. Who may open what, what a card may show
and why something is refused is decided by the functions behind those pages
(``views_crush_connect``, ``views_connect_cycle``, ``views_connect_chat``).
A gate that sends the browser to another page answers ``open_page`` here, with
that page's path: the app opens it as a crush.lu page.

Onboarding, the Connect profile, the coach call, Coach's Pick and pausing are
still pages.
"""

from datetime import datetime, time
from functools import wraps

from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import pgettext
from django.views.decorators.http import require_GET, require_POST

from . import member_app_push
from .api_member_app import _error, _json_object, _tabs, member_app_api, signed_in
from .decorators import ratelimit
from .models import UserReport
from .services.connect_chat import (
    accept_venue,
    block_chat_partner,
    cancel_venue,
    chat_is_open,
    confirm_meeting,
    propose_venue,
    sync_chat_state,
)

User = get_user_model()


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


def _text(data, key):
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _when(moment):
    """With Luxembourg's offset, like the event times."""
    return timezone.localtime(moment).isoformat() if moment else None


# --------------------------------------------------------------------------
# What one member may see of another
# --------------------------------------------------------------------------


def _photo_json(request, profile, photo_field):
    from .templatetags.crush_media import profile_photo, served_photo_focus

    context = {"request": request}
    url = profile_photo(context, profile, photo_field)["photo_url"]
    if not url:
        return None
    return {
        "url": request.build_absolute_uri(url),
        # Per cent from the left and the top, set by a coach; None = default.
        "focus": served_photo_focus(context, profile, photo_field),
    }


def _photos_json(request, profile):
    """The main photo, then the coach-reviewed others, as on the pages."""
    fields = ["photo_1", *profile.get_coach_reviewed_secondary_photo_fields()]
    photos = (_photo_json(request, profile, field) for field in fields)
    return [photo for photo in photos if photo]


def _badge_json(profile):
    """``components/coach_verified_badge.html`` and the lines below it."""
    verification = profile.public_verification
    badge = {
        "met": (
            _("Met in person"),
            _("A Crush Coach met this member at a Crush.lu event."),
        ),
        "identity": (
            _("Identity verified"),
            _("This member verified their identity with LuxID."),
        ),
        "in_person": (
            _("In-person photo verified"),
            _("Photo verified in person by a Crush Coach"),
        ),
        "video": (
            _("Video verified"),
            _(
                "A Crush coach compared this member with their photo on a live video call"
            ),
        ),
        "voice": (
            pgettext("profile call badge", "Coach verified"),
            _("A Crush coach spoke with this member on a call"),
        ),
    }.get(verification.kind)
    if badge is None:
        return None
    more = []
    if verification.kind == "met":
        if verification.luxid:
            more.append(_("Verified with LuxID"))
        if profile.is_photo_verified and profile.is_photo_review_approved:
            more.append(_("Main photo checked in person"))
    return {
        "kind": verification.kind,
        "label": badge[0],
        "text": badge[1],
        "more": more,
    }


def _member_json(request, user):
    """A Connect card: exactly what the website's card shows."""
    profile = user.crushprofile
    membership = user.crush_connect_membership
    return {
        "id": user.pk,
        "name": user.first_name or _("A member"),
        "ageRange": profile.age_range if profile.age else None,
        "photos": _photos_json(request, profile),
        "photoReviewed": profile.is_photo_review_approved,
        "badge": _badge_json(profile),
        "languages": [str(label) for label in membership.languages_display],
        "interests": [item.label for item in membership.interests.all()[:3]],
    }


def _partner_json(request, user, *, photo_hidden):
    """The other person in a chat. Without the right to see their photo there
    is no badge either: it vouches for a photo this member may not see."""
    profile = user.crushprofile
    return {
        "id": user.pk,
        "name": user.first_name or _("A member"),
        "photos": [] if photo_hidden else _photos_json(request, profile),
        "photoReviewed": profile.is_photo_review_approved,
        "badge": None if photo_hidden else _badge_json(profile),
    }


# --------------------------------------------------------------------------
# Connect home
# --------------------------------------------------------------------------


def _week_json(summary):
    session = summary["session"]
    timeline = summary["timeline"] or {}
    next_at = timeline.get("next_at")
    if next_at is not None and timeline["next_kind"] == "opens":
        # A day, not a moment: midnight in Luxembourg.
        next_at = timezone.make_aware(datetime.combine(next_at, time.min))
    return {
        "reviewOpen": summary["review_open"],
        # 1 discover, 2 review, 3 request, 4 chat, 5 coffee; None: nothing left
        # to wait for this week.
        "step": timeline.get("step"),
        "next": timeline.get("next_kind"),
        "nextAt": _when(next_at),
        "day": session.current_day_number if session else None,
        "days": summary["cycle_length"],
        "done": summary["daily_completed"],
        "total": summary["daily_total"],
    }


def _next_step_json(unlock):
    """The next open step of "Unlock Crush Connect"."""
    if not unlock or unlock["is_complete"]:
        return None
    steps = [step for part in unlock["parts"] for step in part["steps"]]
    step = next((step for step in steps if step["is_next"]), None)
    if step is None:
        return None
    return {
        "done": unlock["completed_count"],
        "total": unlock["total_count"],
        "title": str(step["title"]),
        "text": str(step["description"]),
        "button": str(step["cta_label"]),
        "path": step["cta_url"],
    }


@member_get
def connect(request):
    from .services.connect_summary import get_connect_summary
    from .templatetags.verification_tags import verification_funnel
    from .views_crush_connect import _hub_access_blocker, connect_hub_state

    user = request.user
    summary = None
    if _hub_access_blocker(user) is None:
        summary = get_connect_summary(user)
    if summary is None or not summary["nav_access"]:
        # Still preparing, or not open to them: the website explains the steps.
        return _open_page(_tabs(user)["connect"])

    hub = connect_hub_state(request)
    membership = hub["membership"]
    photo_step = hub["blocking_step"] if summary["cycle_access"] else None
    funnel = verification_funnel({"request": request})
    call, pick, lobby = hub["real_person_call"], hub["coach_pick"], hub["active_lobby"]
    return JsonResponse(
        {
            "paused": bool(membership and membership.is_paused),
            "visible": summary["is_visible"],
            "requests": summary["pending_requests"],
            "chats": summary["chat_count"],
            "unreadChats": summary["unread_chats"],
            # None: no access to Connect Week, only to requests and chats.
            "week": _week_json(summary) if summary["cycle_access"] else None,
            "photoStep": photo_step
            and {
                "text": str(photo_step["description"]),
                "button": str(photo_step["cta_label"]),
                "path": photo_step["cta_url"],
            },
            "nextStep": _next_step_json(hub["connect_unlock"]),
            "verification": funnel
            and {
                "title": str(funnel["title"]),
                "text": str(funnel["body"]),
                "path": reverse("crush_lu:connect_verification"),
            },
            "coachCall": call and {"coach": call["coach_name"], "path": call["url"]},
            "coachNote": str(hub["real_person_check_note"] or "") or None,
            "coachPick": pick
            and {
                "accepted": pick.status == "accepted",
                "path": reverse("crush_lu:crush_connect_coach_pick"),
            },
            "lobby": lobby
            and {
                "title": lobby.event.title,
                "recap": lobby.lobby_phase == "recap",
                "path": reverse("crush_lu:event_lobby", args=[lobby.event_id]),
            },
            "peopleMet": (
                {
                    "count": hub["people_ive_met_count"],
                    "path": reverse("crush_lu:event_lobby_people"),
                }
                if hub["event_lobby_enabled"]
                else None
            ),
            "mixPath": reverse("crush_lu:crush_connect_catalogue_status"),
            "profilePath": reverse("crush_lu:crush_connect_profile_edit"),
            "pausePath": (
                reverse("crush_lu:crush_connect_pause")
                if membership and membership.is_onboarded
                else None
            ),
        }
    )


@member_post
def connect_reactivate(request, data):
    """End the member's own pause (``crush_connect_reactivate``)."""
    membership = getattr(request.user, "crush_connect_membership", None)
    if (
        membership is None
        or membership.onboarded_at is None
        or membership.excluded_by_coach
    ):
        return _open_page(_tabs(request.user)["connect"])
    membership.reactivate()
    return JsonResponse({"ok": True})


# --------------------------------------------------------------------------
# Connect Week: today's cards, the review, the one request
# --------------------------------------------------------------------------


def _choices(choices):
    return [{"value": value, "label": str(label)} for value, label in choices]


@member_get
def week(request):
    """Today's cards. ``reviewOpen``: the five days are over, see ``review``."""
    from .views_connect_cycle import (
        _connect_week_access_blocker,
        week_home_state,
        week_photo_blocker,
    )

    photo_blocker = week_photo_blocker(request.user)
    if photo_blocker is not None:
        response, text = photo_blocker
        return _open_page(response.url, text)
    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return _open_page(blocker.url)

    state = week_home_state(request.user)
    if state is None:
        return JsonResponse({"reviewOpen": True})

    def card_json(card):
        questions = card.target_user.crush_connect_membership.active_gate_questions
        return {
            "id": card.pk,
            "done": card.is_completed,
            "member": _member_json(request, card.target_user),
            "questions": (
                []
                if card.is_completed
                else [
                    {"id": gate.question_id, "text": gate.question.text}
                    for gate in questions
                ]
            ),
        }

    return JsonResponse(
        {
            "reviewOpen": False,
            "day": state["day_number"],
            "days": state["cycle_length"],
            "reviewOn": state["review_date"].isoformat(),
            "cards": [card_json(card) for card in state["cards"]],
            "feedback": state["feedback_session"]
            and {
                "sentiments": _choices(state["feedback_sentiments"]),
                "fits": _choices(state["feedback_match_qualities"]),
            },
        }
    )


@member_post
def week_card_answer(request, data, card_id):
    """``{"answers": {"<question id>": true, …}}``"""
    from .views_connect_cycle import _connect_week_access_blocker, answer_card

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return _open_page(blocker.url)
    answers = data.get("answers")
    if not isinstance(answers, dict):
        return _error("invalid_request", 400)
    level, text = answer_card(
        request.user,
        card_id,
        lambda pk: {True: "yes", False: "no"}.get(answers.get(str(pk))),
    )
    if level != "success":
        return _refused("not_saved", text)
    return JsonResponse({"message": str(text)})


@member_post
def week_feedback(request, data):
    from .views_connect_cycle import _connect_week_access_blocker, save_week_feedback

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return _open_page(blocker.url)
    answers = {
        key: _text(data, key)
        for key in ("action", "sentiment", "match_quality", "comment")
    }
    if save_week_feedback(request.user, answers) == "incomplete":
        return _refused("incomplete", _("Please tell us how the week went."))
    return JsonResponse({"ok": True})


@member_get
def review(request):
    from .views_connect_cycle import _connect_week_access_blocker, week_review_state

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return _open_page(blocker.url)
    state = week_review_state(request.user)
    if state is None:
        return _error("not_open", 409)

    sent = state["sent_request"]
    return JsonResponse(
        {
            "open": state["review_active"],
            "closesAt": _when(state["session"].review_expires_at),
            "sent": sent
            and {
                "memberId": sent.recipient_id,
                "name": sent.recipient.first_name or _("them"),
                "status": sent.status,
                "chatId": sent.chat.pk if sent.status == "accepted" else None,
            },
            "cards": [
                {
                    "id": item["card"].pk,
                    "member": _member_json(request, item["target"]),
                    "suggested": item["target"].pk == state["highlight_user_id"],
                    # The member's own guesses, never the other's answers.
                    "guesses": item["answers"],
                }
                for item in state["review_items"]
            ],
        }
    )


@member_post
def review_request(request, data, card_id):
    """Send the week's one request."""
    from .views_connect_cycle import (
        _connect_week_access_blocker,
        request_reviewed_member,
    )

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return _open_page(blocker.url)
    refused, text = request_reviewed_member(request.user, card_id, request)
    if refused:
        return _refused(refused, text)
    return JsonResponse({"message": str(text)})


# --------------------------------------------------------------------------
# Requests received
# --------------------------------------------------------------------------


@member_get
def requests(request):
    from .services.connect_cycle import get_pending_inbox
    from .views_connect_cycle import connect_inbox_blocker

    blocker = connect_inbox_blocker(request.user)
    if blocker is not None:
        return _open_page(blocker.url)
    return JsonResponse(
        {
            "items": [
                {
                    "id": item.pk,
                    "member": _member_json(request, item.requester),
                    "answerUntil": _when(item.expires_at),
                }
                for item in get_pending_inbox(request.user)
            ]
        }
    )


@member_post
def request_answer(request, data, request_id):
    """``{"accept": true}`` opens a chat; ``false`` ends it for good."""
    from .views_connect_cycle import (
        answer_request,
        answered_request_text,
        connect_inbox_blocker,
    )

    blocker = connect_inbox_blocker(request.user)
    if blocker is not None:
        return _open_page(blocker.url)
    accept = data.get("accept")
    if not isinstance(accept, bool):
        return _error("invalid_request", 400)
    answered = answer_request(request.user, request_id, accept, request)
    text = answered_request_text(answered)
    if answered.status != ("accepted" if accept else "declined"):
        return _refused("gone", text)
    return JsonResponse(
        {
            "message": str(text),
            "chatId": answered.chat.pk if answered.status == "accepted" else None,
        }
    )


# --------------------------------------------------------------------------
# Chats
# --------------------------------------------------------------------------


def _chat_status(chat):
    """Blocked reads as closed: nobody is told that they were blocked."""
    return "closed" if chat.status == "blocked" else chat.status


@member_get
def chats(request):
    from .views_connect_chat import member_chats

    def chat_json(chat):
        last = chat.latest_message
        photo = None
        if not chat.partner_photo_hidden:
            photo = _photo_json(request, chat.partner.crushprofile, "photo_1")
        return {
            "id": chat.pk,
            "name": chat.partner.first_name or _("A member"),
            "photo": photo,
            "status": _chat_status(chat),
            "closesAt": _when(chat.expires_at) if chat_is_open(chat) else None,
            "unread": chat.unread_count,
            "lastMessage": last
            and {
                "text": last.message,
                "mine": last.sender_id == request.user.pk,
                "sentAt": last.sent_at.isoformat(),
            },
        }

    return JsonResponse(
        {"items": [chat_json(chat) for chat in member_chats(request.user)]}
    )


def _plan_json(chat, user):
    plan = getattr(chat, "coffee_date", None)
    if plan is None or plan.status == "cancelled":
        return None
    venue = plan.venue_location
    first = chat.participant_1_id == user.pk
    confirmed_at = (
        plan.participant_1_confirmed_at if first else plan.participant_2_confirmed_at
    )
    return {
        "status": plan.status,
        "mine": plan.proposer_id == user.pk,
        "venueId": venue.pk if venue else None,
        "place": venue.name if venue else plan.custom_venue_name,
        "city": venue.city if venue else "",
        "address": venue.address if venue else plan.custom_venue_address,
        "date": plan.proposed_date.isoformat(),
        "time": plan.proposed_time_slot,
        "confirmedByMe": confirmed_at is not None,
    }


def _chat_response(request, chat_id):
    from .views_connect_chat import _chat_expiry_json, _message_json, chat_state

    state = chat_state(request.user, chat_id)
    chat, is_open = state["chat"], state["is_open"]
    if is_open:
        member_app_push.chat_is_on_screen(chat, request.user)
    return JsonResponse(
        {
            "id": chat.pk,
            "status": _chat_status(chat),
            "is_open": is_open,
            **_chat_expiry_json(chat),
            "partner": _partner_json(
                request, state["partner"], photo_hidden=state["partner_photo_hidden"]
            ),
            "plan": _plan_json(chat, request.user),
            "venues": (
                [
                    {
                        "id": venue.pk,
                        "name": venue.name,
                        "city": venue.city,
                        "address": venue.address,
                    }
                    for venue in state["venues"]
                ]
                if is_open
                else []
            ),
            "today": state["today"].isoformat(),
            "maxLength": state["message_max_length"],
            "safetyPath": f"{reverse('crush_lu:support')}#safety",
            "messages": [
                _message_json(message, request.user)
                for message in state["chat_messages"]
            ],
            "has_older": state["has_older"],
        }
    )


@member_get
def chat(request, chat_id):
    return _chat_response(request, chat_id)


def _open_chat(request, chat_id):
    from .views_connect_chat import _get_participant_chat

    return sync_chat_state(_get_participant_chat(request.user, chat_id))


@member_get
def chat_messages(request, chat_id):
    """New messages ``after`` one, or older ones ``before`` one. The app asks
    every few seconds while the chat is on the screen, so the plan comes along:
    the other member may just have changed it."""
    from .views_connect_chat import message_page

    open_chat = _open_chat(request, chat_id)
    if chat_is_open(open_chat):
        member_app_push.chat_is_on_screen(open_chat, request.user)
    try:
        page = message_page(open_chat, request.user, request.GET)
    except ValueError:
        return _error("invalid_request", 400)
    return JsonResponse({**page, "plan": _plan_json(open_chat, request.user)})


@member_post
@ratelimit(key="user", rate="60/m", method="POST")
def chat_send(request, data, chat_id):
    from .views_connect_chat import SEND_REFUSALS, _get_participant_chat, post_message
    from .views_connect_cycle import refusal

    try:
        return JsonResponse(
            post_message(
                _get_participant_chat(request.user, chat_id),
                request.user,
                _text(data, "text"),
                _text(data, "submissionId"),
            )
        )
    except ValueError as reason:
        return _refused(
            *refusal(reason, SEND_REFUSALS, _("Couldn't send that message."))
        )


@member_post
def chat_read(request, data, chat_id):
    from .views_connect_chat import mark_read

    open_chat = _open_chat(request, chat_id)
    ids = data.get("messageIds")
    if not isinstance(ids, list):
        return _error("invalid_request", 400)
    if chat_is_open(open_chat):
        try:
            mark_read(open_chat, request.user, ids)
        except (TypeError, ValueError):
            return _error("invalid_request", 400)
    return JsonResponse({"ok": True})


@member_post
def chat_plan(request, data, chat_id):
    """Suggest a coffee date, or change the one there is."""
    from .views_connect_chat import PLAN_REFUSALS, _get_participant_chat
    from .views_connect_cycle import refusal

    venue_id = data.get("venueId")
    try:
        propose_venue(
            _get_participant_chat(request.user, chat_id),
            request.user,
            venue_location_id=venue_id if isinstance(venue_id, int) else None,
            custom_venue_name=_text(data, "place"),
            custom_venue_address=_text(data, "address"),
            proposed_date=_text(data, "date"),
            proposed_time_slot=_text(data, "time"),
        )
    except ValueError as reason:
        return _refused(*refusal(reason, PLAN_REFUSALS, _("Couldn't save that plan.")))
    return _chat_response(request, chat_id)


@member_post
def chat_plan_answer(request, data, chat_id):
    """``{"action": "accept" | "cancel" | "met"}``"""
    from .views_connect_chat import (
        MEETING_REFUSALS,
        PLAN_ANSWER_REFUSALS,
        _get_participant_chat,
    )
    from .views_connect_cycle import refusal

    participant_chat = _get_participant_chat(request.user, chat_id)
    plan = getattr(participant_chat, "coffee_date", None)
    action = data.get("action")
    if plan is None or action not in ("accept", "cancel", "met"):
        return _error("invalid_request", 400)
    try:
        if action == "accept":
            accept_venue(plan, request.user)
        elif action == "cancel":
            cancel_venue(plan, request.user)
        else:
            confirm_meeting(participant_chat, plan, request.user)
    except ValueError as reason:
        if action == "met":
            answer = refusal(reason, MEETING_REFUSALS, _("Couldn't record that."))
        else:
            answer = refusal(
                reason, PLAN_ANSWER_REFUSALS, _("That plan can't be changed right now.")
            )
        return _refused(*answer)
    return _chat_response(request, chat_id)


# --------------------------------------------------------------------------
# Block and report
# --------------------------------------------------------------------------


@member_get
def report_reasons(request):
    return JsonResponse({"items": _choices(UserReport.REASON_CHOICES)})


@member_post
@ratelimit(key="user", rate="30/h", method="POST")
def chat_block(request, data, chat_id):
    """Ends the chat for good; ``tellCoach`` also reports it to the coaches."""
    from .views_connect_chat import _get_participant_chat

    block_chat_partner(
        _get_participant_chat(request.user, chat_id),
        request.user,
        escalate=data.get("tellCoach") is True,
    )
    return JsonResponse({"ok": True})


@member_post
@ratelimit(key="user", rate="30/h", method="POST")
def member_block(request, data, user_id):
    from .views_moderation import _block

    if user_id == request.user.pk:
        return _error("invalid_request", 400)
    _block(request.user, get_object_or_404(User, pk=user_id))
    return JsonResponse({"ok": True})


@member_post
@ratelimit(key="user", rate="20/h", method="POST")
def member_report(request, data, user_id):
    from .services.user_reports import file_user_report
    from .views_moderation import _block_for_report

    if user_id == request.user.pk:
        return _error("invalid_request", 400)
    target = get_object_or_404(User, pk=user_id)
    report = file_user_report(
        request.user,
        target,
        reason=_text(data, "reason"),
        details=_text(data, "details"),
        source=_text(data, "source"),
        source_id=data.get("sourceId"),
    )
    if data.get("alsoBlock") is True:
        _block_for_report(request.user, target, report.source, report.source_id)
    return JsonResponse({"ok": True})
