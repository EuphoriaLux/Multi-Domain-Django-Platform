"""Crush Cache in the member app (``/api/app/v1/events/<id>/cache/``)."""

import io
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.utils import timezone
from PIL import Image

from crush_lu import views_crush_cache
from crush_lu.models import CrushCoach, CrushProfile, EventRegistration
from crush_lu.models.crush_cache import (
    CacheChallenge,
    CacheChallengeAttempt,
    CacheHunt,
    CacheStation,
    CacheTeam,
    CacheTeamMember,
    CacheTeamProgress,
)
from crush_lu.models.moderation import UserBlock
from crush_lu.services import cache_rotations
from crush_lu.services.cache_arrivals import mark_arrived
from crush_lu.tests.test_member_app_api import API, _book, _event, _member
from crush_lu.tests.test_member_app_booking import (
    LANGUAGES,
    _app,
    _assert_page_says,
    _get,
    _post,
)
from crush_lu.tests.test_member_app_evening import _compare_with_the_apps_copy

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

GELLE_FRA = {"lat": 49.60972, "lng": 6.12917, "accuracy": 8}
PONT_ADOLPHE = {"lat": 49.60750, "lng": 6.12722, "accuracy": 8}


@pytest.fixture(autouse=True)
def hunts_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_CACHE_ENABLED = True
    settings.CHANNEL_LAYERS = {}


@pytest.fixture
def lea():
    return _member("lea")


@pytest.fixture
def paul():
    return _member("paul")


@pytest.fixture
def app(lea):
    return _app(lea)


@pytest.fixture
def event():
    return _event(
        title="City Hunt Night",
        event_type="crush_cache",
        date_time=timezone.now() - timedelta(minutes=30),
    )


@pytest.fixture
def hunt(event):
    """A place to reach, a code to find, then a photo to take."""
    hunt = CacheHunt.objects.create(
        event=event,
        title="Old Town Hunt",
        description="Find three hidden spots in the old town.",
        created_by=_member("host"),
        team_size_max=2,
    )
    statue = CacheStation.objects.create(
        hunt=hunt,
        order=1,
        name="Gëlle Fra",
        intro_text="She holds a wreath over the city.",
        unlock_mode="gps",
        latitude="49.609720",
        longitude="6.129170",
        radius_meters=30,
        completion_message="She has seen a lot.",
    )
    bar = CacheStation.objects.create(
        hunt=hunt, order=2, name="The bar", unlock_mode="qr", manual_code="BAR234"
    )
    bridge = CacheStation.objects.create(
        hunt=hunt,
        order=3,
        name="Pont Adolphe",
        unlock_mode="gps_qr",
        manual_code="PNT234",
        latitude="49.607500",
        longitude="6.127220",
    )
    CacheChallenge.objects.create(
        station=statue,
        challenge_order=1,
        challenge_type="multiple_choice",
        question="What does she hold?",
        options={"A": "A wreath", "B": "A sword"},
        correct_answer="A",
        success_message="Of laurel.",
    )
    CacheChallenge.objects.create(
        station=statue,
        challenge_order=2,
        question="Which year is carved at her feet?",
        correct_answer="1923",
        hint_1="Between the wars.",
        hint_2="It ends with a three.",
    )
    CacheChallenge.objects.create(
        station=bar,
        challenge_type="open_text",
        question="What would you order for your team?",
    )
    CacheChallenge.objects.create(
        station=bridge, challenge_type="photo_task", question="All of you on the bridge"
    )
    return hunt


def _team(hunt, *users, name="The Foxes"):
    team = CacheTeam.objects.create(hunt=hunt, name=name, join_code=name[-5:].upper())
    for user in users:
        registration = EventRegistration.objects.filter(
            event=hunt.event, user=user
        ).first() or _book(user, hunt.event, "attended")
        CacheTeamMember.objects.create(hunt=hunt, team=team, registration=registration)
    return team


def _start(hunt):
    CacheHunt.objects.filter(pk=hunt.pk).update(
        status="live", started_at=timezone.now()
    )
    hunt.refresh_from_db()


@pytest.fixture
def playing(hunt, lea, paul):
    team = _team(hunt, lea, paul)
    _start(hunt)
    return team


def _question(app, event):
    return _get(app, event, "cache").json()["play"]["question"]


def _answer(app, event, answer, question=None, language="en"):
    pk = question or _question(app, event)["id"]
    return _post(
        app, event, f"cache/questions/{pk}/answer", {"answer": answer}, language
    )


def _picture():
    file = io.BytesIO()
    exif = Image.Exif()
    exif[0x010E] = "where it was taken"
    Image.new("RGB", (40, 30), "purple").save(file, "JPEG", exif=exif)
    return SimpleUploadedFile("bridge.jpg", file.getvalue(), "image/jpeg")


def _send_photo(app, event, photo):
    pk = _question(app, event)["id"]
    return app.post(
        f"{API}/events/{event.pk}/cache/questions/{pk}/photo/", {"photo": photo}
    )


# --------------------------------------------------------------------------
# Who gets in
# --------------------------------------------------------------------------


def test_the_hunt_is_where_the_website_has_one(app, lea, event, hunt, settings):
    assert _get(app, event, "cache").json()["kind"] == "lobby"
    assert _get(_app(lea, "ios"), event, "cache").status_code == 404
    settings.CRUSH_CACHE_ENABLED = False
    assert _get(app, event, "cache").status_code == 404
    settings.CRUSH_CACHE_ENABLED = True
    settings.MEMBER_APP_API_ENABLED = False
    assert _get(app, event, "cache").status_code == 404


def test_on_crush_lu_only_the_opened_walk_exists(app, lea, event, hunt, monkeypatch):
    _book(lea, event, "attended")
    monkeypatch.setenv("DJANGO_ENV", "production")
    for page in ("cache", "cache/join", "cache/walk", "cache/position", "cache/scan"):
        answer = _get(app, event, page) if page == "cache" else _post(app, event, page)
        assert answer.status_code == 404, page
    token = hunt.stations.get(order=2).qr_token
    assert (
        app.post(
            f"{API}/cache/qr/{token}/", {}, content_type="application/json"
        ).status_code
        == 404
    )


def test_somebody_without_a_ticket_only_reads(app, event, hunt, playing):
    stranger = _app(_member("zoe"))

    answer = _get(stranger, event, "cache").json()

    assert answer["kind"] == "lobby"
    assert (answer["team"], answer["socketPath"]) == (None, None)
    lobby = answer["lobby"]
    assert lobby["title"] == "You need to be registered for this event to play."
    assert (lobby["canJoin"], lobby["teams"]) == (False, [])
    assert _post(stranger, event, "cache/position", GELLE_FRA).status_code == 403
    question = hunt.stations.first().challenges.first().pk
    assert _answer(stranger, event, "A", question).status_code == 404


def test_a_cancelled_seat_ends_the_game(app, lea, event, playing):
    assert _get(app, event, "cache").json()["kind"] == "play"
    EventRegistration.objects.filter(user=lea).update(status="cancelled")
    answer = _get(app, event, "cache").json()
    assert (answer["kind"], answer["lobby"]["isRegistered"]) == ("lobby", False)


# --------------------------------------------------------------------------
# Teams
# --------------------------------------------------------------------------


def test_a_team_forms(app, lea, paul, event, hunt):
    _book(lea, event, "attended")
    _book(paul, event, "attended")
    lobby = _get(app, event, "cache").json()["lobby"]
    assert (lobby["canJoin"], lobby["isWaiting"], lobby["title"]) == (True, True, None)

    mine = _post(app, event, "cache/join", {"name": " The Foxes "}).json()
    assert mine["team"]["name"] == "The Foxes"
    assert mine["team"]["members"] == ["Lea"]
    assert mine["team"]["canLeave"] is True
    assert mine["lobby"]["canJoin"] is False

    code = mine["team"]["joinCode"]
    both = _post(_app(paul), event, "cache/join", {"code": code.lower()}).json()
    assert both["team"]["members"] == ["Lea", "Paul"]
    assert both["lobby"]["teams"] == [
        {"name": "The Foxes", "color": both["team"]["color"], "count": 2}
    ]

    zoe = _member("zoe")
    _book(zoe, event, "attended")
    for data, text in (
        ({"code": code}, "That team is already full."),
        ({"code": "XXXXXX"}, "No team found with that code."),
        ({}, "Enter a join code or a new team name."),
    ):
        refused = _post(_app(zoe), event, "cache/join", data)
        assert (refused.status_code, refused.json()["message"]) == (409, text)

    left = _post(app, event, "cache/leave").json()
    assert (left["team"], left["lobby"]["canJoin"]) == (None, True)
    _post(_app(paul), event, "cache/leave")
    assert not CacheTeam.objects.exists()


def test_blocked_members_never_share_a_team(app, lea, paul, event, hunt):
    team = _team(hunt, paul)
    _book(lea, event, "attended")
    UserBlock.objects.create(blocker=paul, blocked=lea)
    refused = _post(app, event, "cache/join", {"code": team.join_code})
    assert refused.status_code == 409
    message = refused.json()["message"]
    assert message == "You can't join this team. Please ask your coach."
    assert team.member_count() == 1


def test_no_team_changes_once_the_hunt_has_started(app, event, playing):
    # Local servers let coaches try hunts out, but Lea is none.
    assert _get(app, event, "cache").json()["team"]["canLeave"] is False
    refused = _post(app, event, "cache/leave")
    assert refused.json()["message"] == "Teams are locked once the hunt has started."
    assert CacheTeamMember.objects.count() == 2


def test_a_hunt_where_the_coach_makes_the_teams(app, lea, event, hunt):
    CacheHunt.objects.update(allow_self_join=False)
    _book(lea, event, "attended")
    lobby = _get(app, event, "cache").json()["lobby"]
    assert lobby["canJoin"] is False
    assert lobby["title"] == "Your coach will assign you to a team."
    assert _post(app, event, "cache/join", {"name": "Me"}).status_code == 409


# --------------------------------------------------------------------------
# On the way
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["map", "compass", "hidden"])
def test_only_a_map_gets_the_coordinates(app, event, hunt, playing, mode):
    CacheHunt.objects.update(navigation_mode=mode)

    response = _get(app, event, "cache")
    station = response.json()["play"]["station"]

    if mode == "map":
        assert station["map"] == {
            "lat": 49.60972,
            "lng": 6.12917,
            "radius": 30,
            "trail": [],
        }
    else:
        assert station["map"] is None
        assert "49.6" not in response.text
    assert station["showsWay"] is (mode != "hidden")
    assert response.json()["play"]["question"] is None
    assert "What does she hold" not in response.text

    fix = _post(app, event, "cache/position", PONT_ADOLPHE).json()
    assert (fix["accepted"], fix["arrived"]) == (True, False)
    if mode == "hidden":
        assert not {"distance_m", "bearing"} & fix.keys()
    else:
        assert 250 < fix["distance_m"] < 320
        assert 20 < fix["bearing"] < 50


def test_arriving_opens_the_questions(app, paul, event, playing):
    assert _post(app, event, "cache/position", GELLE_FRA).json()["arrived"] is True
    for player in (app, _app(paul)):
        play = _get(player, event, "cache").json()["play"]
        assert play["station"]["isUnlocked"] is True
        assert play["station"]["needsLocation"] is False
        assert play["question"]["text"] == "What does she hold?"


@pytest.mark.parametrize(
    "position",
    [{}, {"lat": "x", "lng": 6}, {"lat": 95, "lng": 6}, {"lat": 49, "lng": None}],
)
def test_a_position_that_is_none(app, event, playing, position):
    assert _post(app, event, "cache/position", position).status_code == 400


def test_the_coach_opens_a_station(app, event, hunt, playing):
    """``cache_arrivals.mark_arrived``, when no phone finds its position."""
    station = _get(app, event, "cache").json()["play"]["station"]
    assert (station["needsLocation"], station["isUnlocked"]) == (True, False)
    assert mark_arrived(hunt, playing.pk, station["id"]) == playing
    play = _get(app, event, "cache").json()["play"]
    assert play["station"]["needsLocation"] is False
    assert play["question"]["text"] == "What does she hold?"


# --------------------------------------------------------------------------
# Questions
# --------------------------------------------------------------------------


def test_a_hunt_from_start_to_finish(app, lea, paul, event, hunt, playing):
    other = _team(hunt, _member("zoe"), name="The Owls")
    CacheTeamProgress.objects.create(team=other, total_points=300)
    _post(app, event, "cache/position", GELLE_FRA)

    first = _question(app, event)
    assert (first["kind"], first["number"], first["total"]) == ("choice", 1, 2)
    assert first["options"][1] == {"key": "B", "text": "A sword"}

    wrong = _answer(app, event, "B").json()
    assert (wrong["isWrong"], wrong["celebration"]) == (True, None)
    assert wrong["play"]["question"]["tries"] == 1
    assert "correct" not in json.dumps(wrong)

    right = _answer(app, event, "A").json()
    assert right["celebration"] == {
        "kind": "answer",
        "points": None,
        "text": "Of laurel.",
    }
    assert (right["isWrong"], right["play"]["points"]) == (False, 100)
    second = right["play"]["question"]
    assert (second["kind"], second["number"]) == ("text", 2)
    assert second["hints"] == [
        {"number": 1, "cost": 20, "text": None},
        {"number": 2, "cost": 50, "text": None},
    ]

    # A teammate asks for a hint; both see it, and it costs both.
    hint = _post(
        _app(paul), event, f"cache/questions/{second['id']}/hint", {"number": 1}
    ).json()
    assert hint["play"]["question"]["hints"][0]["text"] == "Between the wars."
    done = _answer(app, event, " 1923 ").json()
    assert done["celebration"] == {
        "kind": "station",
        "points": 180,
        "text": "She has seen a lot.",
    }
    assert done["play"]["station"]["name"] == "The bar"

    # The answer was for the station before.
    late = _answer(_app(paul), event, "1923", second["id"]).json()
    assert (late["celebration"], late["isWrong"]) == (None, False)
    assert late["play"]["points"] == 180

    unknown = _post(app, event, "cache/scan", {"code": "NOPE23"})
    assert unknown.json()["code"] == "unknown_code"
    elsewhere = _post(app, event, "cache/scan", {"code": "PNT234"}).json()
    assert elsewhere["notice"]["tone"] == "warning"
    bar = hunt.stations.get(order=2)
    scan = _post(
        app, event, "cache/scan", {"code": f"https://crush.lu/cache/qr/{bar.qr_token}/"}
    ).json()
    assert scan["notice"] == {
        "text": "Code scanned — The bar unlocked!",
        "tone": "success",
    }
    assert _answer(app, event, "Hot chocolate").json()["celebration"]["points"] == 100

    # Scanned before the phone has said where it is.
    early = _post(app, event, "cache/scan", {"code": "pnt234"}).json()
    assert early["play"]["station"]["isUnlocked"] is False
    assert early["play"]["station"]["needsCode"] is False
    _post(app, event, "cache/position", PONT_ADOLPHE)

    refused = _send_photo(app, event, SimpleUploadedFile("x.jpg", b"no picture"))
    assert refused.json()["code"] == "photo_refused"
    assert _answer(app, event, "here").json()["code"] == "no_photo"
    end = _send_photo(app, event, _picture()).json()
    assert end["celebration"]["kind"] == "hunt"
    assert end["kind"] == "finished"
    result = end["result"]
    assert (result["points"], result["rank"], result["isFinal"]) == (380, 1, False)
    assert [row["name"] for row in result["ranking"]] == ["The Foxes", "The Owls"]
    assert [stop["points"] for stop in result["route"]] == [180, 100, 100]

    stored = CacheChallengeAttempt.objects.exclude(photo="").get()
    assert stored.answered_by == lea
    with Image.open(stored.photo) as photo:
        assert not photo.getexif(), "nobody learns where a photo was taken"


def test_a_photo_task_is_not_answered_in_words(app, event, hunt, playing):
    challenge = CacheChallenge.objects.get(challenge_type="photo_task")
    CacheTeamProgress.objects.create(
        team=playing, current_station=challenge.station, started_at=timezone.now()
    )
    _post(app, event, "cache/position", PONT_ADOLPHE)
    _post(app, event, "cache/scan", {"code": "PNT234"})
    assert _answer(app, event, "done").status_code == 409
    assert (
        app.post(
            f"{API}/events/{event.pk}/cache/questions/{challenge.pk}/photo/"
        ).status_code
        == 400
    )


def test_a_question_waits_until_the_team_is_there(app, event, hunt, playing):
    _get(app, event, "cache")
    question = hunt.stations.first().challenges.first().pk
    answer = _answer(app, event, "A", question).json()
    assert (answer["celebration"], answer["play"]["question"]) == (None, None)
    hint = _post(app, event, f"cache/questions/{question}/hint", {"number": 1})
    assert hint.json()["play"]["question"] is None
    assert not CacheChallengeAttempt.objects.exists()


def test_a_question_of_another_hunt(app, event, playing):
    other = CacheHunt.objects.create(
        event=_event(event_type="crush_cache"), title="Other", created_by=_member("x")
    )
    station = CacheStation.objects.create(hunt=other, order=1, name="Elsewhere")
    question = CacheChallenge.objects.create(station=station, question="?")
    assert _answer(app, event, "1", question.pk).status_code == 404


# --------------------------------------------------------------------------
# A code opened with the phone's camera
# --------------------------------------------------------------------------


def _open_code(app, station):
    return app.post(
        f"{API}/cache/qr/{station.qr_token}/", {}, content_type="application/json"
    )


def test_a_code_from_outside_leads_into_the_hunt(app, event, hunt, playing):
    bar = hunt.stations.get(order=2)
    CacheTeamProgress.objects.create(
        team=playing, current_station=bar, started_at=timezone.now()
    )
    answer = _open_code(app, bar).json()
    assert (answer["id"], answer["kind"]) == (event.pk, "play")
    assert answer["notice"]["tone"] == "success"
    assert answer["play"]["station"]["isUnlocked"] is True


def test_a_code_for_somebody_without_a_team(app, event, hunt):
    answer = _open_code(app, hunt.stations.get(order=2))
    assert answer.status_code == 409
    assert answer.json()["code"] == "open_page"
    assert answer.json()["path"] == f"/en/events/{event.pk}/cache/"
    assert answer.json()["message"] == "Join a team first, then scan the code again."


def test_a_code_of_a_hunt_that_is_not_open(app, event, hunt, playing, monkeypatch):
    """As on the page: on crush.lu a hunt is dark until it is opened."""
    bar = hunt.stations.get(order=2)
    CacheTeamProgress.objects.create(
        team=playing, current_station=bar, started_at=timezone.now()
    )
    monkeypatch.setenv("DJANGO_ENV", "production")
    assert _get(app, event, "cache").status_code == 404
    assert _open_code(app, bar).status_code == 404
    CacheHunt.objects.update(open_in_production=True)
    assert _get(app, event, "cache").status_code == 200
    assert _open_code(app, bar).json()["play"]["station"]["isUnlocked"] is True


# --------------------------------------------------------------------------
# The same words as the website
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_app_says_the_same_as_the_pages(app, lea, event, hunt, language):
    path = f"/{language}/events/{event.pk}/cache/"
    said = _get(app, event, "cache", language).json()["lobby"]
    _assert_page_says(lea, path, {"title": said["title"], "text": said["text"]})
    _book(lea, event, "attended")
    CacheHunt.objects.update(allow_self_join=False)
    said = _get(app, event, "cache", language).json()["lobby"]
    _assert_page_says(lea, path, {"title": said["title"]})


# --------------------------------------------------------------------------
# The Christmas walk
# --------------------------------------------------------------------------


@pytest.fixture
def walk(monkeypatch):
    """Eight players at four markets, and a clock to turn."""
    coach = CrushCoach.objects.create(user=_member("coach"), is_active=True)
    event = _event(
        title="Four markets",
        event_type="crush_cache",
        date_time=timezone.now(),
        max_participants=8,
    )
    event.coaches.add(coach)
    call_command("setup_cache_christmas", event_id=event.pk, coach_id=coach.pk)
    hunt = event.cache_hunt
    teams = list(hunt.teams.order_by("pk"))
    phones = {}
    for index, seat in enumerate("ABCDEFGH"):
        user = _member(f"player{seat}")
        user.first_name = f"Player {seat}"
        user.save()
        CrushProfile.objects.filter(user=user).update(gender="FFMM"[index % 4])
        CacheTeamMember.objects.create(
            hunt=hunt,
            team=teams[index // 4],
            registration=_book(user, event, "attended"),
        )
        phones[seat] = _app(user)
    clock = SimpleNamespace(now=timezone.now())
    monkeypatch.setattr(cache_rotations, "now", lambda: clock.now)
    monkeypatch.setattr(
        views_crush_cache, "timezone", SimpleNamespace(now=lambda: clock.now)
    )
    walk = SimpleNamespace(
        event=event, hunt=hunt, coach=coach, phones=phones, clock=clock
    )

    def start():
        answer = _app(coach.user).post(f"/en/events/{event.pk}/cache/coach/start/")
        assert answer.status_code == 302
        hunt.refresh_from_db()
        assert hunt.is_live

    def state(seat, language="en", **data):
        return _post(phones[seat], event, "cache/walk", data, language).json()

    def arrive(seat):
        station = hunt.stations.get(pk=state(seat)["stationId"])
        return _post(
            phones[seat],
            event,
            "cache/position",
            {
                "lat": float(station.latitude),
                "lng": float(station.longitude),
                "accuracy": 5,
                "station_id": station.pk,
            },
        ).json()

    def wait(seconds):
        clock.now += timedelta(seconds=seconds)
        cache.clear()

    def play_market():
        """Every round there, up to the tap that sends the group on."""
        arrive("A")
        arrive("E")
        while (now := state("A"))["phase"] == "change":
            state("E", start_round=now["round"])
            wait(300)
        return now

    walk.start, walk.state, walk.arrive, walk.wait = start, state, arrive, wait
    walk.play_market = play_market
    return walk


def test_the_walk_to_the_last_riddle(walk):
    lobby = _get(walk.phones["A"], walk.event, "cache").json()
    assert (lobby["kind"], lobby["lobby"]["isWaiting"]) == ("lobby", True)
    assert lobby["team"]["joinCode"] is None
    assert lobby["lobby"]["note"].startswith("Keep this page open.")
    walk.start()
    assert _get(walk.phones["A"], walk.event, "cache").json()["kind"] == "walk"

    navigate = walk.state("A")
    assert (navigate["phase"], navigate["seat"]) == ("navigate", "A")
    assert (navigate["station"], navigate["stationName"]) == (
        1,
        "Place de Paris · Niklosmaart",
    )
    assert walk.arrive("A")["arrived"] is True
    assert walk.state("B")["phase"] == "waiting"
    assert walk.state("B")["arrivedTeams"] == 1
    walk.arrive("E")

    for number, seat in ((1, "B"), (2, "C")):
        change = walk.state("A")
        assert (change["phase"], change["round"]) == ("change", number)
        assert (change["secondsLeft"], change["task"]) == (0, None)
        assert change["partner"] == {"seat": seat, "name": f"Player {seat}"}
        started = walk.state("A", start_round=number)
        assert (started["phase"], started["rounds"]) == ("round", 7)
        assert started["secondsLeft"] == 300
        assert started["task"]["cards"]
        walk.wait(299)
        assert walk.state("H", start_round=number)["secondsLeft"] == 1
        walk.wait(1)
    done = walk.state("A")
    assert (done["phase"], done["round"], done["station"]) == ("leave", None, 1)
    for _twice in range(2):
        onwards = walk.state("E", leave_station=done["stationId"])
        assert (onwards["phase"], onwards["station"]) == ("navigate", 2)

    walk.arrive("A")
    walk.arrive("E")
    assert walk.state("A")["teamsMeet"] is False
    walk.state("A", start_round=3)
    walk.wait(300)
    assert walk.state("A")["teamsMeet"] is True
    for _market in range(2):
        done = walk.play_market()
        assert done["phase"] == "leave"
        walk.state("A", leave_station=done["stationId"])
    last = walk.play_market()
    assert last["phase"] == "finale"
    assert last["clue"] != walk.state("E")["clue"]

    assert walk.state("A", answer="snow")["isWrong"] is True
    solved = walk.state("E", "fr", answer="Un sourire")
    assert (solved["phase"], solved["isSolved"]) == ("finished", True)
    assert walk.state("H")["isSolved"] is True


@pytest.mark.parametrize("tap", ["1", True, 1.5, [1]])
def test_a_tap_names_a_round_or_a_market(walk, tap):
    walk.start()
    for name in ("start_round", "leave_station"):
        answer = _post(walk.phones["A"], walk.event, "cache/walk", {name: tap})
        assert (answer.status_code, answer.json()["code"]) == (400, "invalid_request")


def test_a_position_for_the_market_before(walk):
    walk.start()
    late = _post(
        walk.phones["A"], walk.event, "cache/position", {**GELLE_FRA, "station_id": 0}
    )
    assert (late.status_code, late.json()["error"]) == (409, "stale_station")


def test_a_walk_has_no_questions_and_no_codes(walk):
    walk.start()
    phone, event = walk.phones["A"], walk.event
    question = CacheChallenge.objects.filter(station__hunt=walk.hunt).first().pk
    assert _answer(phone, event, "x", question).status_code == 404
    code = walk.hunt.stations.first().manual_code
    assert _post(phone, event, "cache/scan", {"code": code}).status_code == 404


def test_only_hunts_with_a_clock_have_a_walk(app, event, playing):
    assert _post(app, event, "cache/walk").status_code == 404


# --------------------------------------------------------------------------
# The app's tests
# --------------------------------------------------------------------------


def test_the_hunts_the_app_is_tested_with_look_like_real_ones(
    app, lea, paul, event, hunt, walk
):
    """The app's own tests play these. ``WRITE_APP_FIXTURES=1`` rewrites the
    files."""
    steps = []

    def step(name, answer):
        assert answer.status_code == 200, name
        steps.append({"name": name, "answer": answer.json()})

    def look(name):
        step(name, _get(app, event, "cache"))

    look("no ticket")
    _book(lea, event, "attended")
    look("no team")
    step("own team", _post(app, event, "cache/join", {"name": "The Foxes"}))
    hunt.teams.update(join_code="FXS234", color="#f97316")
    _team(hunt, paul, name="The Owls")
    look("waiting")
    _start(hunt)
    look("map")
    step("fix", _post(app, event, "cache/position", PONT_ADOLPHE))
    step("arrived", _post(app, event, "cache/position", GELLE_FRA))
    look("choice")
    step("wrong", _answer(app, event, "B"))
    step("right", _answer(app, event, "A"))
    question = _question(app, event)["id"]
    step("hint", _post(app, event, f"cache/questions/{question}/hint", {"number": 1}))
    step("station done", _answer(app, event, "1923"))
    step("wrong code", _post(app, event, "cache/scan", {"code": "PNT234"}))
    step("scanned", _post(app, event, "cache/scan", {"code": "BAR234"}))
    step("bar done", _answer(app, event, "Hot chocolate"))
    _post(app, event, "cache/scan", {"code": "PNT234"})
    _post(app, event, "cache/position", PONT_ADOLPHE)
    look("photo")
    step("finished", _send_photo(app, event, _picture()))
    _compare_with_the_apps_copy("cache", steps)

    steps = []
    phone = walk.phones["A"]

    def walk_step(name, **data):
        steps.append({"name": name, "answer": walk.state("A", **data)})

    steps.append({"name": "lobby", "answer": _get(phone, walk.event, "cache").json()})
    walk.start()
    steps.append({"name": "live", "answer": _get(phone, walk.event, "cache").json()})
    walk_step("navigate")
    walk.arrive("A")
    walk_step("waiting")
    walk.arrive("E")
    walk_step("round", start_round=1)
    walk.wait(300)
    walk_step("change")
    walk.state("A", start_round=2)
    walk.wait(300)
    walk_step("leave")
    for _market in range(3):
        walk.state("A", leave_station=walk.state("A")["stationId"])
        walk.play_market()
    walk_step("finale")
    walk_step("wrong word", answer="snow")
    walk_step("solved", answer="smile")
    _compare_with_the_apps_copy("cache_walk", steps)
