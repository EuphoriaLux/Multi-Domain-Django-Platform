"""Crush Cache in the member app: ``/api/app/v1/events/<id>/cache/``.

One address answers where the member's team stands: forming in the lobby, on the
way to a station, at a question, or done. Who may play, what counts and what a
player may know of a station come from ``views_crush_cache`` and the services
behind it, as on the website. In particular the coordinates of a station are only
in an answer when the hunt shows a map; else the phone gets a distance and a
direction for each position it sends.

In the Christmas walk (``rotation_mode``) everyone shares one round:
``…/cache/walk/`` is ``cache_rotations.synchronize``, and ``go_on`` for a tap.
"""

from math import ceil

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .api_member_app import (
    _error,
    _open_page,
    _refused,
    member_app_api,
    member_get,
    member_post,
    signed_in,
)
from .api_member_app_connect import _text
from .decorators import ratelimit
from .models.crush_cache import CacheStation
from .views_crush_cache import (
    UNKNOWN_CODE,
    HuntRefusal,
    _challenge_of,
    _get_hunt_or_404,
    _get_membership,
    _get_registration,
    _play_context,
    answer_challenge,
    join_team,
    leave_team,
    move_walk_on,
    record_position,
    reveal_hint,
    scan_station,
    station_for_code,
    sync_walk,
)


def _is_rehearsing(request):
    """A coach or their practice member trying a hunt out. Never on crush.lu."""
    from .services.cache_rehearsal import (
        cache_rehearsal_enabled,
        resolve_rehearsal_actor,
    )

    return cache_rehearsal_enabled() and resolve_rehearsal_actor(request) is not None


def _notice(level, text):
    return {"text": str(text), "tone": messages.DEFAULT_TAGS[level]}


# --------------------------------------------------------------------------
# Where the team stands
# --------------------------------------------------------------------------


def _hunt_json(request, hunt, **extra):
    """``cache_lobby`` and ``cache_play`` in one: what the member sees now."""
    membership = _get_membership(hunt, request.user)
    is_rehearsing = _is_rehearsing(request)
    data = {
        "id": hunt.event_id,
        "game": hunt.game_name,
        "title": hunt.title,
        "event": hunt.event.title,
        "eventPath": reverse("crush_lu:event_detail", args=[hunt.event_id]),
        # Only members of a team and hosts are let in there.
        "socketPath": f"/ws/cache/{hunt.pk}/" if membership else None,
        "team": (
            _team_json(hunt, membership.team, is_rehearsing) if membership else None
        ),
        "links": (
            [
                {
                    "label": _("All test caches"),
                    "path": reverse("crush_lu:cache_rehearsal"),
                }
            ]
            if is_rehearsing
            else []
        ),
        "lobby": None,
        "play": None,
        "result": None,
        "notice": None,
        "celebration": None,
        "isWrong": False,
        **extra,
    }
    if membership is None or hunt.status == "draft":
        kind = "lobby"
        data["lobby"] = _lobby_json(request, hunt, membership)
    elif hunt.rotation_mode:
        kind = "walk"
    else:
        context = _play_context(hunt, membership)
        if context["progress"].is_finished or hunt.status == "finished":
            kind = "finished"
            data["result"] = _result_json(hunt, context)
        else:
            kind = "play"
            data["play"] = _play_json(request, hunt, context)
    return {"kind": kind, **data}


def _is_walk_for_checked_in(hunt):
    """The Christmas walk on crush.lu: the start makes the teams."""
    return hunt.production_beta and hunt.event.cache_balanced_teams


def _team_json(hunt, team, is_rehearsing):
    # In a walk the coach makes the teams: no codes, no names, no leaving.
    is_walk = hunt.rotation_mode
    members = [] if is_walk else team.members.select_related("registration__user")
    profiles = [
        getattr(member.registration.user, "crushprofile", None) for member in members
    ]
    return {
        "name": team.name,
        "color": team.color,
        "joinCode": None if is_walk else team.join_code,
        "members": [
            profile.display_name if profile else _("Attendee") for profile in profiles
        ],
        "canLeave": not is_walk
        and (is_rehearsing or (hunt.status == "draft" and hunt.allow_self_join)),
    }


def _lobby_json(request, hunt, membership):
    registered = _get_registration(hunt, request.user) is not None
    teams_at_start = _is_walk_for_checked_in(hunt)
    can_form_teams = (
        registered
        and hunt.status != "finished"
        and hunt.allow_self_join
        and not hunt.rotation_mode
    )
    text = hunt.description
    if teams_at_start:
        text = _("Explore four Christmas markets and meet everyone in your group.")
        if hunt.status == "draft" or len(hunt.rotation_roster or []) == 7:
            text += " " + _("With seven players, everyone gets one solo challenge.")
    title = note = None
    if not registered:
        title = _("You need to be registered for this event to play.")
    elif hunt.status == "finished":
        title = _("This hunt has finished.")
    elif teams_at_start and hunt.status == "draft":
        title = _("Check in with your coach by the tree on Place de Paris.")
        note = _(
            "Teams form automatically at the start. Only checked-in players can play. No one can join later."
        )
    elif teams_at_start:
        title = _("The hunt has started. No one can join now.")
    elif hunt.rotation_mode and membership:
        note = _("Keep this page open. It shows you a new partner in every round.")
    elif membership is None and not can_form_teams:
        title = _("Your coach will assign you to a team.")
    return {
        "text": text or None,
        "title": title,
        "note": note,
        "isRegistered": registered,
        "isWaiting": registered and hunt.status == "draft",
        "canJoin": can_form_teams and membership is None,
        "teamSize": None if teams_at_start else hunt.team_size_max,
        "teams": (
            [
                {
                    "name": team.name,
                    "color": team.color,
                    "count": team.member_count(),
                }
                for team in hunt.teams.order_by("created_at")
            ]
            if registered and not (teams_at_start and hunt.status == "draft")
            else []
        ),
    }


def _photo_url(request, photo):
    return request.build_absolute_uri(photo.url) if photo else None


def _play_json(request, hunt, context):
    station, attempt = context["station"], context["attempt"]
    play = {
        "points": context["progress"].total_points,
        "stations": context["station_count"],
        "station": None,
        "question": None,
    }
    if station is None:
        return play
    play["station"] = {
        "id": station.pk,
        "order": station.order,
        "name": station.name,
        "text": station.intro_text or None,
        "photoUrl": _photo_url(request, station.photo),
        "needsLocation": context["needs_gps"],
        "needsCode": station.requires_qr and attempt.scanned_at is None,
        "isUnlocked": attempt.is_unlocked,
        # A hidden station only says when the team has arrived.
        "showsWay": hunt.navigation_mode != "hidden",
        "map": _map_json(hunt, context) if context["show_map"] else None,
    }
    if attempt.is_unlocked:
        play["question"] = _question_json(context)
    return play


def _map_json(hunt, context):
    station = context["station"]
    return {
        "lat": float(station.latitude),
        "lng": float(station.longitude),
        "radius": station.radius_meters,
        # The way the team has come.
        "trail": [
            {"lat": float(done.latitude), "lng": float(done.longitude)}
            for done in hunt.stations.filter(
                attempts__team=context["team"],
                attempts__completed_at__isnull=False,
                latitude__isnull=False,
                longitude__isnull=False,
            ).order_by("order")
        ],
    }


def _question_json(context):
    challenge = context["current_challenge"]
    if challenge is None:
        return None
    states = context["challenge_states"]
    attempt = context["current_challenge_attempt"]
    used = context["current_hints_used"]
    kind = challenge.challenge_type
    options = challenge.options if kind == "multiple_choice" else None
    return {
        "id": challenge.pk,
        "kind": ("choice" if options else "photo" if kind == "photo_task" else "text"),
        "text": challenge.question,
        "options": [
            {"key": key, "text": str(text)} for key, text in (options or {}).items()
        ],
        "points": challenge.points_awarded,
        "number": 1 + [c.pk for c, _ca in states].index(challenge.pk),
        "total": len(states),
        "tries": attempt.attempts_count if attempt else 0,
        "lastAnswer": attempt.last_answer if attempt else "",
        "hints": [
            {
                "number": number,
                "cost": challenge.get_hint_cost(number),
                "text": challenge.get_hint(number) if number in used else None,
            }
            for number in (1, 2, 3)
            if challenge.get_hint(number)
        ],
    }


def _result_json(hunt, context):
    team = context["team"]
    ranking = hunt.get_leaderboard()
    return {
        "points": context["progress"].total_points,
        "rank": next(
            (row["rank"] for row in ranking if row["team_id"] == team.pk), None
        ),
        # Others may still be out there.
        "isFinal": hunt.status == "finished",
        "ranking": [
            {
                "name": row["team_name"],
                "color": row["team_color"],
                "points": row["points"],
                "isMine": row["team_id"] == team.pk,
                "hasFinished": row["is_finished"],
            }
            for row in ranking
        ],
        "route": [
            {
                "name": attempt.station.name,
                "points": attempt.points_earned,
                "isDone": attempt.completed_at is not None,
            }
            for attempt in team.station_attempts.select_related("station").order_by(
                "station__order"
            )
        ],
    }


@member_get
@ratelimit(key="user", rate="60/m", method="GET")
def hunt(request, event_id):
    hunt = _get_hunt_or_404(event_id, request)
    extra = {}
    membership = _get_membership(hunt, request.user)
    if (
        membership
        and hunt.is_live
        and not hunt.rotation_mode
        and _is_rehearsing(request)
    ):
        from .services.cache_rehearsal import maybe_daily_reset_team

        _progress, was_reset = maybe_daily_reset_team(hunt, membership.team)
        if was_reset:
            extra["notice"] = _notice(
                messages.INFO, _("New day — your run was reset to Station 1.")
            )
    return JsonResponse(_hunt_json(request, hunt, **extra))


# --------------------------------------------------------------------------
# Teams
# --------------------------------------------------------------------------


@member_post
@ratelimit(key="user", rate="20/m", method="POST")
def hunt_join(request, data, event_id):
    """``{"code": "ABC234"}`` or ``{"name": "The Foxes"}`` for a new team."""
    hunt = _get_hunt_or_404(event_id, request)
    try:
        join_team(
            hunt, request.user, code=_text(data, "code"), name=_text(data, "name")
        )
    except HuntRefusal as refusal:
        return _refused("refused", refusal.text)
    return JsonResponse(_hunt_json(request, hunt))


@member_post
def hunt_leave(request, data, event_id):
    hunt = _get_hunt_or_404(event_id, request)
    try:
        leave_team(hunt, request.user, is_rehearsing=_is_rehearsing(request))
    except HuntRefusal as refusal:
        return _refused("refused", refusal.text)
    return JsonResponse(_hunt_json(request, hunt))


# --------------------------------------------------------------------------
# On the way
# --------------------------------------------------------------------------


@member_post
@ratelimit(key="user", rate="60/m", method="POST")
def hunt_position(request, data, event_id):
    """``{"lat": 49.6, "lng": 6.13, "accuracy": 12, "station_id": 3}``. crush.lu
    decides whether the team has arrived."""
    hunt = _get_hunt_or_404(event_id, request)
    membership = _get_membership(hunt, request.user)
    if membership is None:
        return _error("no_team", 403)
    answer, status = record_position(hunt, membership, data)
    return JsonResponse(answer, status=status)


@member_post
@ratelimit(key="user", rate="20/m", method="POST")
def hunt_scan(request, data, event_id):
    """``{"code": "…"}``: what a QR code says, or the letters below it."""
    hunt = _get_hunt_or_404(event_id, request)
    station = station_for_code(hunt, _text(data, "code"))
    if station is None:
        return _refused("unknown_code", UNKNOWN_CODE)
    try:
        notice = scan_station(station, request.user)
    except HuntRefusal as refusal:
        return _refused("refused", refusal.text)
    return JsonResponse(
        _hunt_json(request, hunt, notice=_notice(*notice) if notice else None)
    )


@member_post
@ratelimit(key="user", rate="20/m", method="POST")
def hunt_link(request, data, token):
    """A station's QR code opened with the phone's own camera
    (``cache_qr_scan``)."""
    station = get_object_or_404(
        CacheStation.objects.select_related("hunt__event"), qr_token=token
    )
    hunt = _get_hunt_or_404(station.hunt.event_id, request)
    try:
        notice = scan_station(station, request.user)
    except HuntRefusal as refusal:
        path = reverse("crush_lu:cache_lobby", args=[hunt.event_id])
        return _open_page(path, refusal.text)
    return JsonResponse(
        _hunt_json(request, hunt, notice=_notice(*notice) if notice else None)
    )


# --------------------------------------------------------------------------
# At a station
# --------------------------------------------------------------------------


def _at_station(request, event_id, challenge_id):
    """``(hunt, team, challenge)``; without a challenge when the hunt is over."""
    hunt = _get_hunt_or_404(event_id, request)
    membership = _get_membership(hunt, request.user)
    if hunt.rotation_mode or membership is None:
        raise Http404
    challenge = _challenge_of(hunt, challenge_id)
    return hunt, membership.team, challenge if hunt.is_live else None


def _judge(request, event_id, challenge_id, answer, photo=None):
    hunt, team, challenge = _at_station(request, event_id, challenge_id)
    if challenge is None:
        return JsonResponse(_hunt_json(request, hunt))
    outcome = answer_challenge(hunt, team, request.user, challenge, answer, photo)
    station = challenge.station
    extra = {}
    if outcome["result"] == "no_photo":
        return _refused("no_photo", _("Please take a photo to complete this task."))
    if outcome["result"] == "wrong":
        extra["isWrong"] = True
    elif outcome["result"] == "correct":
        is_done = outcome["station_completed"]
        extra["celebration"] = {
            "kind": (
                "hunt"
                if outcome["hunt_completed"]
                else "station" if is_done else "answer"
            ),
            "points": outcome["station_points"] if is_done else None,
            "text": (
                station.completion_message if is_done else challenge.success_message
            )
            or None,
        }
    return JsonResponse(_hunt_json(request, hunt, **extra))


@member_post
@ratelimit(key="user", rate="20/m", method="POST")
def hunt_answer(request, data, event_id, challenge_id):
    """``{"answer": "1839"}``, or the key of an option."""
    answer = _text(data, "answer")
    if not answer.strip():
        return _error("invalid_request", 400)
    return _judge(request, event_id, challenge_id, answer)


@member_app_api
@signed_in
@require_POST
@ratelimit(key="user", rate="20/m", method="POST")
def hunt_photo(request, event_id, challenge_id):
    """A photo task. A form, because a picture does not fit into JSON."""
    from .utils.image_processing import process_uploaded_image

    photo = request.FILES.get("photo")
    if photo is None:
        return _error("invalid_request", 400)
    try:
        photo = process_uploaded_image(photo)
    except ValidationError as refusal:
        return _refused("photo_refused", " ".join(refusal.messages))
    return _judge(request, event_id, challenge_id, "", photo)


@member_post
@ratelimit(key="user", rate="20/m", method="POST")
def hunt_hint(request, data, event_id, challenge_id):
    """``{"number": 1}``. Costs points once the team has the answer."""
    hunt, team, challenge = _at_station(request, event_id, challenge_id)
    number = data.get("number")
    if type(number) is not int:
        return _error("invalid_request", 400)
    if challenge and challenge.get_hint(number):
        reveal_hint(team, challenge, number)
    return JsonResponse(_hunt_json(request, hunt))


# --------------------------------------------------------------------------
# The Christmas walk
# --------------------------------------------------------------------------


@member_post
@ratelimit(key="user", rate="60/m", method="POST")
def hunt_walk(request, data, event_id):
    """Where the group is now. ``{"answer": "…"}`` tries the last riddle.

    ``{"start_round": 2}`` starts the round that ``change`` names,
    ``{"leave_station": 5}`` sends the group on from where it may ``leave``.
    """
    hunt = _get_hunt_or_404(event_id, request)
    if not hunt.rotation_mode:
        raise Http404
    membership = _get_membership(hunt, request.user)
    if membership is None:
        return _error("no_team", 403)
    tap = {name: data.get(name) for name in ("start_round", "leave_station")}
    if any(value is not None and type(value) is not int for value in tap.values()):
        return _error("invalid_request", 400)
    move_walk_on(hunt, **tap)
    state = sync_walk(hunt, membership, _text(data, "answer") or None)
    ends = state["ends_ms"]
    task = state["challenge"] or {}
    return JsonResponse(
        {
            "phase": state["phase"],
            "secondsLeft": (
                max(0, ceil((ends - state["server_ms"]) / 1000)) if ends else 0
            ),
            "station": state.get("station"),
            "stationId": state.get("station_id"),
            "stationName": state.get("station_name"),
            "hint": state.get("hint"),
            "seat": state["seat"],
            "partner": state["partner"],
            "isSolo": state["solo"],
            "round": state["round"],
            "rounds": state.get("total_rounds"),
            "arrivedTeams": state["arrived_teams"],
            "task": (
                {
                    "title": task["title"],
                    "text": task["instructions"],
                    "cards": list(task.get("cards") or []),
                }
                if task
                else None
            ),
            # From here on both teams walk together.
            "teamsMeet": state["round"] == 4 and state.get("player_count") != 6,
            "clue": state["clue"] or None,
            "isWrong": state.get("incorrect", False),
            "isSolved": state["solved"],
        }
    )
