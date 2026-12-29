"""The evening in the member app: the buttons for a checked-in member and the
live quiz (``/api/app/v1/events/<id>/quiz/`` and ``ws/quiz/<id>/``)."""

import json
import os
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.consumers import QuizConsumer
from crush_lu.models import CrushProfile
from crush_lu.models.quiz import QuizEvent, QuizQuestion, QuizRound
from crush_lu.services.quiz_rotation import assign_table_on_checkin
from crush_lu.tests.test_member_app_api import (
    API,
    APP_FIXTURES,
    _book,
    _event,
    _member,
    _shape,
)
from crush_lu.tests.test_member_app_booking import (
    LANGUAGES,
    _app,
    _assert_page_says,
    _get,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture(autouse=True)
def api_on(settings, monkeypatch):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_EVENT_LOBBY_ENABLED = True
    settings.CRUSH_CACHE_ENABLED = True
    # The consumer would close the connection the test runs on.
    monkeypatch.setattr("channels.db.close_old_connections", lambda *a, **kw: None)


@pytest.fixture
def lea():
    return _member("lea")


@pytest.fixture
def app(lea):
    return _app(lea)


def _tonight(**overrides):
    return _event(**{"date_time": timezone.now() - timedelta(minutes=30), **overrides})


# --------------------------------------------------------------------------
# The buttons
# --------------------------------------------------------------------------

EVENINGS = {
    "quiz": ({"event_type": "quiz_night"}, ["quiz/"]),
    "parents": ({"event_type": "single_parents"}, ["quiz/"]),
    "vote": (
        {"event_type": "mixer", "enable_activity_voting": True},
        ["voting/lobby/"],
    ),
    "afterwards": (
        {"event_type": "mixer", "date_time": timedelta(hours=-5)},
        ["attendees/"],
    ),
    "quiz afterwards": (
        {"event_type": "quiz_night", "date_time": timedelta(hours=-5)},
        ["quiz/", "attendees/"],
    ),
    "days later": ({"event_type": "quiz_night", "date_time": timedelta(days=-9)}, []),
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("evening", EVENINGS)
def test_the_buttons_of_the_event_page(app, lea, evening, language):
    fields, pages = EVENINGS[evening]
    fields = dict(fields)
    if "date_time" in fields:
        fields["date_time"] = timezone.now() + fields["date_time"]
    event = _tonight(**fields)
    _book(lea, event, "attended")

    actions = _get(app, event, language=language).json()["evening"]

    base = f"/{language}/events/{event.pk}/"
    assert [action["path"] for action in actions] == [base + page for page in pages]
    if actions:
        _assert_page_says(lea, base, [action["label"] for action in actions])
        browser = Client()
        browser.force_login(lea)
        page = browser.get(base).content.decode()
        for action in actions:
            assert f'href="{action["path"]}"' in page
    ticket = _get(app, event, "ticket", language=language).json()
    assert ticket["evening"] == actions
    home = app.get(f"{API}/home/", headers={"Accept-Language": language}).json()
    assert [evening["actions"] for evening in home["evenings"]] == (
        [actions] if actions else []
    )


@pytest.mark.parametrize(
    "cta, page",
    [
        ("enter_live", "/en/events/{}/lobby/"),
        ("enter_recap", "/en/events/{}/lobby/"),
        ("finish_connect", "/en/id/connect/onboarding/?event_id={}"),
        ("promo_only", None),
        (None, None),
    ],
)
def test_the_lobby_button_follows_its_own_rule(app, lea, monkeypatch, cta, page):
    event = _tonight(event_type="mixer")
    _book(lea, event, "attended")
    monkeypatch.setattr(
        "crush_lu.services.event_lobby.lobby_cta", lambda *args, **kwargs: cta
    )

    actions = _get(app, event).json()["evening"]

    assert [action["path"] for action in actions] == (
        [page.format(event.pk)] if page else []
    )
    if page:
        _assert_page_says(lea, f"/en/events/{event.pk}/", [actions[0]["label"]])


def test_nothing_to_join_before_the_check_in(app, lea):
    event = _tonight(enable_activity_voting=True)
    assert _get(app, event).json()["evening"] == []
    _book(lea, event)
    assert _get(app, event).json()["evening"] == []
    assert _get(app, event, "ticket").json()["evening"] == []
    assert app.get(f"{API}/home/").json()["evenings"] == []


def test_home_shows_the_latest_evening_first(app, lea):
    yesterday = _event(title="Before", date_time=timezone.now() - timedelta(hours=20))
    now = _tonight(title="Now")
    for event in (yesterday, now):
        _book(lea, event, "attended")

    evenings = app.get(f"{API}/home/").json()["evenings"]

    assert [(e["event"]["title"], e["isLive"]) for e in evenings] == [
        ("Now", True),
        ("Before", False),
    ]


# --------------------------------------------------------------------------
# The live quiz
# --------------------------------------------------------------------------


def _guest(name, gender, event):
    user = _member(name)
    CrushProfile.objects.filter(user=user).update(gender=gender)
    user.refresh_from_db()
    _book(user, event, "attended")
    return user


def _quiz(event, host):
    """Two rounds: a choice and a hidden word, then a picture for double points."""
    quiz = QuizEvent.objects.create(event=event, created_by=host, num_tables=2)
    first = QuizRound.objects.create(
        quiz=quiz, title="Icebreaker", title_de="Aufwärmen", sort_order=0
    )
    bonus = QuizRound.objects.create(
        quiz=quiz, title="Pictures", sort_order=1, is_bonus=True, time_per_question=20
    )
    QuizQuestion.objects.create(
        round=first,
        text="What is the capital of Luxembourg?",
        text_de="Wie heißt die Hauptstadt von Luxemburg?",
        choices=[
            {"text": "Luxembourg City", "is_correct": True},
            {"text": "Esch-sur-Alzette", "is_correct": False},
            {"text": "Differdange", "is_correct": False},
        ],
        choices_de=[
            {"text": "Luxemburg-Stadt", "is_correct": True},
            {"text": "Esch an der Alzette", "is_correct": False},
            {"text": "Differdingen", "is_correct": False},
        ],
        sort_order=0,
        points=10,
    )
    QuizQuestion.objects.create(
        round=first,
        text="With the taste of the poison, {{paradise}}",
        question_type="open_ended",
        correct_answer="paradise",
        sort_order=1,
        points=5,
    )
    QuizQuestion.objects.create(
        round=bonus,
        text="Is this Vianden?",
        question_type="true_false",
        choices=[
            {"text": "True", "is_correct": True},
            {"text": "False", "is_correct": False},
        ],
        media_kind="video",
        media_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        media_description="A castle on a hill",
        sort_order=0,
        points=10,
    )
    return quiz


@pytest.fixture
def host():
    return _member("host")


def _evening(host, event_type="quiz_night"):
    event = _tonight(event_type=event_type)
    quiz = _quiz(event, host)
    guests = {
        name: _guest(name, gender, event)
        for name, gender in (("lea", "F"), ("paul", "M"), ("marie", "F"), ("jean", "M"))
    }
    for user in guests.values():
        assign_table_on_checkin(quiz, user)
    return quiz, guests


def test_the_quiz_is_for_checked_in_guests(client, host, settings):
    quiz, guests = _evening(host)
    event = quiz.event
    booked = _member("booked")
    _book(booked, event)

    assert _get(_app(guests["lea"]), event, "quiz").status_code == 200
    assert _get(_app(booked), event, "quiz").status_code == 404
    assert _get(_app(_member("stranger")), event, "quiz").status_code == 404
    assert _get(client, event, "quiz").status_code == 401
    assert _get(_app(guests["lea"]), _tonight(), "quiz").status_code == 404
    settings.MEMBER_APP_API_ENABLED = False
    assert _get(_app(guests["lea"]), event, "quiz").status_code == 404


def test_the_seat_is_the_one_the_page_shows(host):
    quiz, guests = _evening(host)
    app = _app(guests["lea"])

    answer = _get(app, quiz.event, "quiz").json()

    assert answer["seat"] == app.get(f"/api/quiz/{quiz.pk}/my-assignment/").json()
    assert answer["seat"]["table_number"] == 1
    assert answer["seat"]["tablemates"] == [{"display_name": "Paul", "role": "anchor"}]
    assert (answer["tables"], answer["scoring"]) == (True, True)
    assert answer["socketPath"] == f"/ws/quiz/{quiz.pk}/"


class Room:
    """The live connections to one quiz, with a channel layer in memory."""

    def __init__(self, quiz):
        self.quiz = quiz
        self.phones = {}
        self.groups = {}

    def connect(self, user, name=None):
        phone = QuizConsumer()
        phone.channel_name = name or user.username
        phone.channel_layer = self
        phone.scope = {
            "user": user,
            "url_route": {"kwargs": {"quiz_id": self.quiz.pk}},
        }
        phone.accept, phone.close = AsyncMock(), AsyncMock()
        phone.received = []

        async def send_json(message):
            # Through JSON, as over the wire. The app does not read the two
            # maps, whose keys are database ids.
            message = json.loads(json.dumps(message))
            for ids in ("assignments", "scored_tables"):
                message["data"].pop(ids, None)
            phone.received.append(message)

        phone.send_json = send_json
        self.phones[phone.channel_name] = phone
        async_to_sync(phone.connect)()
        phone.accept.assert_awaited()
        return phone

    async def group_add(self, group, name):
        self.groups.setdefault(group, set()).add(name)

    async def group_discard(self, group, name):
        self.groups[group].discard(name)

    async def group_send(self, group, message):
        for name in sorted(self.groups.get(group, ())):
            handler = getattr(self.phones[name], message["type"].replace(".", "_"))
            await handler(message)

    @staticmethod
    def send(phone, action, **fields):
        async_to_sync(phone.receive_json)({"action": action, **fields})


class Recorder:
    """What a guest's phone gets during an evening, step by step."""

    def __init__(self, room, user):
        self.room = room
        self.app = _app(user)
        self.user = user
        self.phone = None
        self.steps = []

    def step(self, name):
        received = self.phone.received
        self.steps.append(
            {
                "name": name,
                "quiz": _get(self.app, self.room.quiz.event, "quiz").json(),
                "messages": list(received),
            }
        )
        received.clear()


def _score_all(room, host, correct):
    question = QuizEvent.objects.get(pk=room.quiz.pk).get_current_question()
    for table in room.quiz.tables.order_by("table_number"):
        room.send(
            host,
            "score_table",
            table_id=table.pk,
            question_id=question.pk,
            is_correct=correct[table.table_number],
        )


def _play_quiz_night(host_user):
    quiz, guests = _evening(host_user)
    room = Room(quiz)
    host = room.connect(host_user)
    lea = Recorder(room, guests["lea"])
    lea.phone = room.connect(lea.user)
    lea.step("waiting")
    room.send(host, "start_quiz")
    lea.step("first question")
    _score_all(room, host, {1: True, 2: False})
    lea.step("right")
    room.send(host, "next_question")
    lea.step("hidden word")
    _score_all(room, host, {1: False, 2: True})
    lea.step("wrong")
    room.send(host, "next_question")
    lea.step("round over")
    lea.phone = room.connect(lea.user, "again")
    lea.step("opened again")
    room.send(host, "rotate")
    lea.step("move")
    room.send(host, "next_question")
    lea.step("video")
    room.send(host, "pause_quiz")
    room.send(host, "resume_quiz")
    lea.step("pause")
    _score_all(room, host, {1: True, 2: True})
    room.send(host, "show_leaderboard")
    lea.step("standings")
    room.send(host, "next_question")
    lea.step("finished")
    return lea.steps


def _play_parents_night(host_user):
    quiz, guests = _evening(host_user, "single_parents")
    room = Room(quiz)
    host = room.connect(host_user)
    lea = Recorder(room, guests["lea"])
    lea.phone = room.connect(lea.user)
    paul = room.connect(guests["paul"])
    lea.step("waiting")
    room.send(host, "start_quiz")
    lea.step("question")
    question = QuizEvent.objects.get(pk=quiz.pk).get_current_question().pk
    room.send(paul, "submit_table_answer", question_id=question, text="A picnic")
    lea.step("a tablemate answers")
    room.send(lea.phone, "submit_table_answer", question_id=question, text="Karaoke")
    room.send(lea.phone, "submit_table_answer", question_id=question, text=" ")
    lea.step("own answer, then an empty one")
    room.send(host, "show_answers")
    lea.step("on the screen")
    lea.phone = room.connect(lea.user, "again")
    lea.step("opened again")
    room.send(host, "end_quiz")
    lea.step("finished")
    return lea.steps


def _compare_with_the_apps_copy(name, answer):
    file = APP_FIXTURES / f"{name}.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(answer, indent=2, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(answer), name


def test_the_evenings_the_app_is_tested_with_look_like_real_ones(host):
    """The app's own tests play these evenings from start to end. If this fails,
    the quiz changed: old versions of the app still read the old messages, so
    add fields rather than rename them. ``WRITE_APP_FIXTURES=1`` rewrites the
    files."""
    steps = _play_quiz_night(host)

    assert {
        step["name"]: [m["type"].removeprefix("quiz.") for m in step["messages"]]
        for step in steps
    } == {
        "waiting": ["state", "my_assignment"],
        "first question": ["status", "question"],
        "right": ["table_scored", "table_scored", "reveal_scores", "leaderboard"],
        "hidden word": ["question"],
        "wrong": ["table_scored", "table_scored", "reveal_scores", "leaderboard"],
        "round over": ["status"],
        "opened again": ["state", "my_assignment"],
        "move": ["rotate"],
        "video": ["question"],
        "pause": ["status", "status", "question"],
        "standings": [
            "table_scored",
            "table_scored",
            "reveal_scores",
            "leaderboard",
            "leaderboard",
        ],
        "finished": ["status"],
    }
    # Nothing a guest gets before the reveal gives the answer away.
    for step in steps:
        if step["name"] not in ("wrong", "standings"):
            text = json.dumps(step)
            assert "correct_answer" not in text
            assert "choices_with_answers" not in text
            assert "paradise" not in text

    _compare_with_the_apps_copy("quiz_night", steps)
    lea = User.objects.get(first_name="Lea")
    _compare_with_the_apps_copy("home_evening", _app(lea).get(f"{API}/home/").json())


def test_an_evening_without_scores(host):
    steps = _play_parents_night(host)

    assert {
        step["name"]: [m["type"].removeprefix("quiz.") for m in step["messages"]]
        for step in steps
    } == {
        "waiting": ["state", "my_assignment"],
        "question": ["status", "question"],
        "a tablemate answers": ["table_answer"],
        "own answer, then an empty one": ["table_answer", "error"],
        "on the screen": ["answers_shown"],
        "opened again": ["state", "my_assignment"],
        "finished": ["status"],
    }
    _compare_with_the_apps_copy("quiz_parents", steps)
