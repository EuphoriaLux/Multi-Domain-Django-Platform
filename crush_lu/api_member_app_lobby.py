"""The Event Lobby in the member app: ``/api/app/v1/events/<id>/lobby/``.

Who gets in, what a member may see of the others and every rule about signals
and confirmations come from ``views_event_lobby`` and
``services.event_lobby``, as on the website. In particular nobody's name or id
is in an answer before both have chosen each other: people are addressed by
their handle for this event.

The app asks for the whole lobby again whenever something may have changed: on
a hint over the website's WebSocket ``ws/event-lobby/<id>/``, and every few
seconds.
"""

from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone

from .api_member_app import _error, member_get, member_post
from .api_member_app_connect import _text
from .decorators import ratelimit
from .services.event_lobby import (
    PHASE_LIVE,
    block_participant,
    event_lobby_phase,
    get_mutuals,
    get_recap_roster,
    get_roster,
    lobby_state,
    recap_state,
    report_participant,
)
from .views_event_lobby import (
    LOBBY_CLOSED,
    LOBBY_LIVE,
    LOBBY_LOCKED,
    LOBBY_PREVIEW,
    LOBBY_RECAP,
    _get_lobby_event,
    confirm_met,
    enter_lobby,
    locked_card,
    send_signal,
)


def _person_json(request, person):
    focus = person["photo_focus"]
    return {
        "handle": person["handle"],
        "photo": {
            "url": request.build_absolute_uri(person["photo_url"]),
            # Per cent from the left and the top, set by a coach; None = default.
            "focus": [float(part.rstrip("%")) for part in focus.split()] or None,
        },
        # Only of people who have chosen each other, now or at an event before.
        "firstName": person.get("first_name"),
    }


def _tile_json(request, person, *, mutual, chosen):
    return {
        **_person_json(request, person),
        "mutual": mutual,
        "chosen": chosen,
        "met": person["already_met"],
    }


def _live_json(request, event, now, *, preview):
    user = request.user
    state = lobby_state(user, event, now)
    return {
        "kind": "live",
        "title": event.title,
        # A coach who runs the event only watches. The WebSocket is for members.
        "preview": preview,
        "socketPath": None if preview else f"/ws/event-lobby/{event.pk}/",
        "secondsLeft": state["seconds_to_end"],
        "signalsLeft": state["signals_remaining"],
        "signals": state["signals_total"],
        "interested": state["incoming_count"],
        "people": [
            _tile_json(
                request, person, mutual=person["is_mutual"], chosen=person["signalled"]
            )
            for person in get_roster(user, event)
        ],
        "mutuals": [
            _person_json(request, person) for person in get_mutuals(user, event)
        ],
    }


def _recap_json(request, event, now):
    user = request.user
    state = recap_state(user, event, now)
    return {
        "kind": "recap",
        "title": event.title,
        "secondsLeft": state["seconds_to_recap_close"],
        "interested": state["incoming_confirmations"],
        "peoplePath": reverse("crush_lu:event_lobby_people"),
        "people": [
            _tile_json(
                request,
                person,
                mutual=person["is_live_mutual"],
                chosen=person["confirmed"],
            )
            for person in get_recap_roster(user, event)
        ],
    }


@member_get
@ratelimit(key="user", rate="120/m", method="GET")
def lobby(request, event_id):
    event = _get_lobby_event(event_id)
    now = timezone.now()
    phase = event_lobby_phase(event, now)
    kind, detail = enter_lobby(request.user, event, now)
    if kind == LOBBY_PREVIEW:
        kind = LOBBY_LIVE if phase == PHASE_LIVE else LOBBY_CLOSED
    if kind == LOBBY_LIVE:
        answer = _live_json(request, event, now, preview=detail is None)
    elif kind == LOBBY_RECAP:
        answer = _recap_json(request, event, now)
    else:
        answer = {"kind": kind, "title": event.title}
        if kind == LOBBY_LOCKED:
            answer["card"] = locked_card(event, detail, phase)
    return JsonResponse(answer)


def _outcome(result):
    """Someone who left, was blocked or never was there: all the same answer."""
    outcome = result["result"]
    if outcome in ("feature_disabled", "not_participant", "phase_closed"):
        return _error(outcome, 403)
    if outcome == "unknown_participant":
        return _error(outcome, 404)
    return JsonResponse({"result": outcome, "firstName": result.get("first_name")})


@member_post
@ratelimit(key="user", rate="30/m", method="POST")
def lobby_signal(request, data, event_id):
    event = _get_lobby_event(event_id)
    return _outcome(send_signal(request.user, event, _text(data, "handle")))


@member_post
@ratelimit(key="user", rate="60/m", method="POST")
def lobby_confirm(request, data, event_id):
    event = _get_lobby_event(event_id)
    return _outcome(confirm_met(request.user, event, _text(data, "handle")))


@member_post
@ratelimit(key="user", rate="20/h", method="POST")
def lobby_report(request, data, event_id):
    return _outcome(
        report_participant(
            request.user,
            _get_lobby_event(event_id),
            _text(data, "handle"),
            _text(data, "reason") or "other",
            _text(data, "details"),
            also_block=data.get("alsoBlock") is True,
        )
    )


@member_post
@ratelimit(key="user", rate="30/h", method="POST")
def lobby_block(request, data, event_id):
    event = _get_lobby_event(event_id)
    return _outcome(block_participant(request.user, event, _text(data, "handle")))
