"""After an event in the member app: swiping on the people who were there, and
the matches that come out of it.

``/api/app/v1/events/<id>/deck/`` is the website's deck (``event_attendees``),
``/api/app/v1/matches/`` its "My Matches" and the page of one match
(``views_connections``). Who sees whom, when a deck is open and what makes a
match are decided there and in ``services.event_swipes``.

Matches that a coach still arranges (from before swiping) and the decks of the
past-event campaigns stay pages: the app gets ``open_page`` for those.
"""

from uuid import UUID

from django.core.cache import cache
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.translation import gettext as _

from . import member_app_push
from .api_member_app import (
    _error,
    _open_page,
    _refused,
    member_get,
    member_post,
)
from .api_member_app_connect import _badge_json, _photo_json, _text, _when
from .decorators import ratelimit
from .models import CrushProfile, EventConnection, EventRegistration, MeetupEvent
from .views_connections import (
    CAN_MESSAGE,
    CONNECTION_MESSAGE_MAX_LENGTH,
    _approved_messages,
    accept_request,
    connection_partner,
    connections_of,
    deck_blocker,
    decline_request,
    is_private_lead,
    notify_connection_message,
    request_refusal,
    save_contact_choices,
    shared_contacts,
    swipe_on,
)

# How long a message that is sent again after a lost answer is recognised.
RESEND_SECONDS = 60 * 60


def _person_json(request, user):
    """Name and photo as on the cards. The badge vouches for the photo, so there
    is none without it."""
    profile = user.crushprofile
    photo = _photo_json(request, profile, "photo_1")
    return {
        "id": user.pk,
        "name": profile.display_name,
        "ageRange": profile.age_display or None,
        "photos": [photo] if photo else [],
        "badge": _badge_json(profile) if photo else None,
    }


def _interests_json(profile, limit=None):
    """What a member likes to be asked about comes first."""
    chips = profile.event_interest_chips[:limit]
    starters = profile.ask_me_about or []
    return {
        "interests": [str(interest.label) for interest in chips],
        "askMeAbout": [
            str(interest.label) for interest in chips if interest.pk in starters
        ],
    }


# --------------------------------------------------------------------------
# The deck
# --------------------------------------------------------------------------


@member_get
@ratelimit(key="user", rate="60/m", method="GET")
def deck(request, event_id):
    from .services import event_swipes

    user = request.user
    registration = get_object_or_404(
        EventRegistration.objects.select_related("event"),
        event_id=event_id,
        user=user,
        status="attended",
    )
    blocker = deck_blocker(registration)
    if blocker is not None:
        code, text = blocker
        if code == "hidden":
            return _open_page(reverse("crush_lu:past_event_swipes"), text)
        return _refused(code, text)

    event = registration.event
    cards = event_swipes.swipe_deck(user, event)
    total = event_swipes.deck_size(user, event)
    return JsonResponse(
        {
            "title": event.title,
            "closesAt": _when(event_swipes.swipe_deadline(event)),
            "total": total,
            "done": total - len(cards),
            "cards": [
                {
                    **_person_json(request, card["user"]),
                    "city": card["profile"].city or "Luxembourg",
                    **_interests_json(card["profile"], limit=4),
                }
                for card in cards
            ],
            "matches": [
                _match_json(request, match)
                for match in event_swipes.matches_for_user(user, event)
            ],
        }
    )


@member_post
@ratelimit(key="user", rate="300/h", method="POST")
def deck_swipe(request, data, event_id):
    """``{"member": 7, "liked": true}``. Final, and only the member knows,
    unless both like each other: then ``match`` says so."""
    event = get_object_or_404(MeetupEvent, pk=event_id)
    member, liked = data.get("member"), data.get("liked")
    if type(member) is not int or type(liked) is not bool:
        return _error("invalid_request", 400)
    result, refusal = swipe_on(request, event, member, liked)
    if refusal:
        return _refused("refused", refusal)
    return JsonResponse(
        {
            "match": (
                _match_json(request, result["connection"]) if result["match"] else None
            )
        }
    )


# --------------------------------------------------------------------------
# My matches
# --------------------------------------------------------------------------


def _other(connection, user):
    if connection.requester_id == user.pk:
        return connection.recipient
    return connection.requester


def _match_json(request, connection):
    """A match whose chat is open, with where that chat is."""
    from .services.event_swipes import match_chat_route

    name, kwargs = match_chat_route(connection)
    return {
        "id": connection.pk,
        "member": _person_json(request, _other(connection, request.user)),
        "path": reverse(name, kwargs=kwargs),
    }


def _row_json(request, connection):
    """One line of "My Matches"."""
    from .templatetags.connection_status import connection_status_badge

    is_shared = connection.status == "shared"
    status = None
    if is_private_lead(connection):
        status = _("My Crush! — your coach will call you")
    elif connection.status == "pending" and connection.requester_id == request.user.pk:
        status = _("Waiting for response")
    elif not is_shared:
        badge = connection_status_badge(connection, show_coach=True)
        status = f"{badge['label']} {badge['suffix']}".strip()
    row = {
        "id": connection.pk,
        "member": _person_json(request, _other(connection, request.user)),
        "path": reverse("crush_lu:connection_detail", args=[connection.pk]),
        "event": connection.event.title,
        # Where a coach is with it. None once the two can write to each other.
        "status": status,
        "lastMessage": None,
    }
    if is_shared:
        row.update(_match_json(request, connection))
        last = _approved_messages(connection).last()
        row["lastMessage"] = last and {
            "text": last.message,
            "mine": last.sender_id == request.user.pk,
            "sentAt": last.sent_at.isoformat(),
        }
    return row


def matches_path(user):
    """The way to "My Matches", for a member who has any."""
    if any(listed.exists() for listed in connections_of(user)):
        return reverse("crush_lu:my_connections")
    return None


@member_get
def matches(request):
    from .services.event_lobby import get_people_ive_met, lobby_feature_enabled

    sent, received, active = connections_of(request.user)
    people_met = len(get_people_ive_met(request.user)) if lobby_feature_enabled() else 0
    listed = reverse("crush_lu:my_connections")
    return JsonResponse(
        {
            "received": [
                {
                    **_row_json(request, connection),
                    # For versions of the app that answer on the page.
                    "path": f"{listed}#received",
                    "note": connection.requester_note or None,
                }
                for connection in received
            ],
            "active": [_row_json(request, connection) for connection in active],
            "sent": [
                _row_json(request, connection)
                for connection in sent
                if connection.status == "pending" or is_private_lead(connection)
            ],
            "peopleMet": (
                {"count": people_met, "path": reverse("crush_lu:event_lobby_people")}
                if people_met
                else None
            ),
        }
    )


@member_post
@ratelimit(key="user", rate="10/h", method="POST")
def match_answer(request, data, connection_id):
    """``{"accept": true}`` to a request."""
    connection = get_object_or_404(
        EventConnection, pk=connection_id, recipient=request.user
    )
    accept = data.get("accept")
    if type(accept) is not bool:
        return _error("invalid_request", 400)
    refusal = request_refusal(request.user, connection)
    if refusal:
        return _refused("refused", refusal)
    done = (
        accept_request(request, connection) if accept else decline_request(connection)
    )
    return JsonResponse({"message": str(done)})


# --------------------------------------------------------------------------
# One match
# --------------------------------------------------------------------------


def _gone():
    return _refused("gone", _("This connection is no longer available."))


def _shared_connection(user, connection_id):
    """``(connection, other member, None)``, or the answer that says why not."""
    return _connection(user, connection_id, ("shared",))


def _open_chat(user, connection_id):
    """Two who both said yes may write while a coach still arranges the rest."""
    return _connection(user, connection_id, CAN_MESSAGE)


def _connection(user, connection_id, statuses):
    connection, other = connection_partner(user, connection_id)
    if other is None:
        return None, None, _gone()
    if connection.status not in statuses or is_private_lead(connection):
        path = reverse("crush_lu:connection_detail", args=[connection.pk])
        return None, None, _open_page(path)
    return connection, other, None


def _message_json(message, user):
    return {
        "id": message.pk,
        "text": message.message,
        "mine": message.sender_id == user.pk,
        "sent_at": message.sent_at.isoformat(),
        "coach": message.sender.first_name if message.is_coach_message else None,
    }


def _messages_json(connection, user, query):
    from .views_connect_chat import message_rows

    rows, has_older, has_more = message_rows(_approved_messages(connection), query)
    return {
        "is_open": True,
        "messages": [_message_json(row, user) for row in rows],
        "has_older": has_older,
        "has_more": has_more,
    }


def _contact_json(connection, other, user):
    """What the other member chose to share, or why it is missing; and what
    this member shares."""
    contacts = shared_contacts(connection, user)
    name = {"name": other.crushprofile.display_name}
    earlier = _("Shared before contact choices were available")
    if contacts["other_shares_email"]:
        email_note = None
    elif contacts["other_email_predates_choice"]:
        email_note = earlier
    elif contacts["other_has_chosen"]:
        email_note = _("%(name)s chose not to share their email.") % name
    else:
        email_note = _("%(name)s hasn't shared their email yet.") % name
    if contacts["other_shares_phone"]:
        phone_note = None
    elif contacts["other_phone_predates_choice"]:
        phone_note = earlier
    elif contacts["other_has_chosen"]:
        phone_note = _("%(name)s did not share their phone number.") % name
    else:
        phone_note = _("%(name)s hasn't shared their phone number yet.") % name
    own_profile = CrushProfile.objects.get(user=user)
    return {
        "email": None if email_note else other.email,
        "emailNote": email_note,
        "phone": None if phone_note else other.crushprofile.phone_number,
        "phoneNote": phone_note,
        "whatsapp": contacts["whatsapp_number"] or None,
        "sharesEmail": contacts["own_shares_email"],
        # None without a number to share.
        "sharesPhone": (
            contacts["own_shares_phone"] if own_profile.phone_number else None
        ),
    }


def partner_json(request, connection, other):
    """What the page of a connection shows of the other member: the photo and
    what they like only once the two share their profiles."""
    profile = other.crushprofile
    languages = dict(CrushProfile.EVENT_LANGUAGE_CHOICES)
    if connection.status == "shared":
        shared = {
            "vibe": profile.get_event_vibe_display() or None,
            **_interests_json(profile),
        }
    else:
        shared = {"photos": [], "badge": None}
    return {
        **_person_json(request, other),
        "city": profile.city or None,
        "languages": [
            str(languages.get(code, code)) for code in profile.event_languages
        ],
        **shared,
    }


def _connection_response(request, connection, other):
    user = request.user
    member_app_push.chat_is_on_screen(connection, user)
    coach = connection.assigned_coach
    membership = getattr(user, "crush_connect_membership", None)
    return JsonResponse(
        {
            "id": connection.pk,
            "event": connection.event.title,
            "partner": partner_json(request, connection, other),
            # None while a coach still arranges the match.
            "contact": (
                _contact_json(connection, other, user)
                if connection.status == "shared"
                else None
            ),
            "coachNote": (
                {
                    "coach": coach.user.first_name if coach else "",
                    "text": connection.coach_introduction,
                }
                if connection.coach_introduction
                else None
            ),
            # Matches between Connect members chat there; this one could join.
            "joinConnectPath": (
                reverse("crush_lu:crush_connect_onboarding")
                if connection.flow == EventConnection.FLOW_SWIPE
                and not (membership and membership.is_onboarded)
                else None
            ),
            "maxLength": CONNECTION_MESSAGE_MAX_LENGTH,
            "safetyPath": f"{reverse('crush_lu:support')}#safety",
            **_messages_json(connection, user, {}),
        }
    )


@member_get
def match(request, connection_id):
    """The chat of a match. While a coach still arranges the match, the app gets
    the way to its page first, and from there the chat with ``?chat=1``."""
    from .services.event_swipes import live_connect_chat

    find = _open_chat if request.GET.get("chat") else _shared_connection
    connection, other, refusal = find(request.user, connection_id)
    if refusal:
        return refusal
    if connection.flow == EventConnection.FLOW_SWIPE:
        # While the pair has a Connect chat, that is the only one.
        chat = live_connect_chat(connection)
        if chat is not None:
            return _open_page(
                reverse("crush_lu:connect_week_chat_detail", args=[chat.pk])
            )
    return _connection_response(request, connection, other)


@member_get
def match_messages(request, connection_id):
    """New messages ``after`` one, or older ones ``before`` one."""
    connection, _member, refusal = _open_chat(request.user, connection_id)
    if refusal:
        return refusal
    member_app_push.chat_is_on_screen(connection, request.user)
    try:
        return JsonResponse(_messages_json(connection, request.user, request.GET))
    except ValueError:
        return _error("invalid_request", 400)


@member_post
@ratelimit(key="user", rate="60/m", method="POST")
def match_send(request, data, connection_id):
    """``{"text": "…", "submissionId": "<UUID>"}``: sent again after a lost
    answer, the same id does not post the message twice."""
    user = request.user
    connection, _member, refusal = _open_chat(user, connection_id)
    if refusal:
        return refusal
    try:
        submission = UUID(_text(data, "submissionId"))
    except ValueError:
        return _error("invalid_request", 400)
    text = _text(data, "text").strip()
    if not 0 < len(text) <= CONNECTION_MESSAGE_MAX_LENGTH:
        return _refused(
            "invalid_message", _("Please enter a valid message (max 500 characters).")
        )
    key = f"crush_lu:connection_message:{connection.pk}:{user.pk}:{submission}"
    with transaction.atomic():
        # One at a time: the app sends again while the first try, whose answer
        # it lost, may still be running.
        EventConnection.objects.select_for_update().get(pk=connection.pk)
        message = connection.messages.filter(pk=cache.get(key), sender=user).first()
        is_new = message is None
        if is_new:
            message = connection.messages.create(sender=user, message=text)
            cache.set(key, message.pk, RESEND_SECONDS)
    if is_new:
        notify_connection_message(message, request)
    return JsonResponse({"message": _message_json(message, user)})


@member_post
@ratelimit(key="user", rate="60/h", method="POST")
def match_contact(request, data, connection_id):
    """``{"email": true, "phone": false}``: what this member shares."""
    connection, other, refusal = _shared_connection(request.user, connection_id)
    if refusal:
        return refusal
    if not all(type(data.get(key)) is bool for key in ("email", "phone")):
        return _error("invalid_request", 400)
    if not save_contact_choices(
        connection,
        request.user,
        share_email=data["email"],
        share_phone=data["phone"],
    ):
        return _gone()
    connection.refresh_from_db()
    return JsonResponse(_contact_json(connection, other, request.user))
