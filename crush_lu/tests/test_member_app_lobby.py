"""The Event Lobby in the member app: ``/api/app/v1/events/<id>/lobby/``.

The rules themselves are tested with the website's lobby
(``test_event_lobby*.py``); the app calls the same functions.
"""

import json
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext

from crush_lu import views_event_lobby
from crush_lu.consumers_event_lobby import EventLobbyConsumer
from crush_lu.models import (
    ConfirmedEncounter,
    CrushCoach,
    CrushProfile,
    EventLobbyParticipation,
    EventMeetSignal,
    ProfilePhotoFraming,
    UserBlock,
    UserDataConsent,
    UserReport,
)
from crush_lu.services import event_lobby as rules
from crush_lu.tests.test_event_lobby import (
    _attend,
    _end_event,
    _handle_of,
    _join,
    _make_event,
    _make_member,
)
from crush_lu.tests.test_member_app_api import API
from crush_lu.tests.test_member_app_booking import (
    LANGUAGES,
    _app,
    _assert_page_says,
    _get,
)
from crush_lu.tests.test_member_app_evening import _compare_with_the_apps_copy

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture(autouse=True)
def lobby_on(settings, monkeypatch):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_EVENT_LOBBY_ENABLED = True
    settings.CRUSH_CONNECT_LAUNCHED = True
    settings.AZURE_ACCOUNT_NAME = ""
    # The consumer would close the connection the test runs on.
    monkeypatch.setattr("channels.db.close_old_connections", lambda *a, **kw: None)


def _person(name, **kwargs):
    user = _make_member(name, **kwargs)
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    return user


@pytest.fixture
def event():
    return _make_event()


@pytest.fixture
def lea(event):
    lea = _person("lea")
    _join(lea, event)
    return lea


@pytest.fixture
def paul(event):
    paul = _person("paul", gender="M")
    _join(paul, event)
    return paul


def _post(user, event, action, **body):
    return _app(user).post(
        f"{API}/events/{event.pk}/lobby/{action}/",
        data=json.dumps(body),
        content_type="application/json",
    )


# --------------------------------------------------------------------------
# Who gets in
# --------------------------------------------------------------------------


def test_only_checked_in_members_learn_that_there_is_a_lobby(client, event, lea):
    assert _get(_app(lea), event, "lobby").json()["kind"] == "live"
    assert _get(client, event, "lobby").status_code == 401
    assert _get(_app(_person("away")), event, "lobby").status_code == 404
    # At the event, but not a member of Crush Connect.
    guest = _person("guest", membership=False, luxid=False, photo=False)
    _attend(guest, event)
    assert _get(_app(guest), event, "lobby").status_code == 404


def test_switched_off(settings, event, lea):
    settings.CRUSH_EVENT_LOBBY_ENABLED = False
    assert _get(_app(lea), event, "lobby").status_code == 404
    for action in ("signal", "confirm", "report", "block"):
        assert _post(lea, event, action, handle="x").status_code == 404


def test_opening_the_lobby_joins_it(event):
    late = _person("late")
    _attend(late, event)
    assert _get(_app(late), event, "lobby").json()["kind"] == "live"
    assert EventLobbyParticipation.objects.filter(event=event, user=late).exists()


def _needs_a_new_photo(user):
    CrushProfile.objects.filter(user=user).update(photo_review_status="needs_revision")


def _photo_in_review(user):
    user.crushprofile.photo_review_states.update(status="pending")


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "why, path",
    [
        (None, "/id/connect/onboarding/?event_id={}"),
        (_needs_a_new_photo, "/id/profile/?section=photos&next="),
        (_photo_in_review, "/id/profile/?section=photos&next="),
    ],
)
@pytest.mark.parametrize("over", [False, True])
def test_what_has_to_be_done_first(event, language, why, path, over):
    member = _person("eve", onboarded=why is not None)
    _attend(member, event)
    if why is not None:
        why(member)
    if over:
        _end_event(event)

    answer = _get(_app(member), event, "lobby", language=language).json()

    assert answer["kind"] == "locked"
    assert "people" not in answer
    card = answer["card"]
    assert card["path"].startswith(f"/{language}{path.format(event.pk)}")
    _assert_page_says(
        member,
        f"/{language}/events/{event.pk}/lobby/",
        [card["title"], card["text"], card["button"]],
    )


def test_a_coach_watches_without_taking_part(event, lea):
    coach = _person("coach", membership=False)
    CrushCoach.objects.create(user=coach, is_active=True)

    answer = _get(_app(coach), event, "lobby").json()

    assert (answer["kind"], answer["preview"]) == ("live", True)
    assert answer["socketPath"] is None
    assert [person["firstName"] for person in answer["people"]] == [None]
    handle = _handle_of(lea, event)
    assert _post(coach, event, "signal", handle=handle).status_code == 403
    _end_event(event)
    assert _get(_app(coach), event, "lobby").json() == {
        "kind": "closed",
        "title": event.title,
    }


# --------------------------------------------------------------------------
# What a member sees of the others
# --------------------------------------------------------------------------


def test_the_same_people_as_on_the_website(event, lea, paul):
    ProfilePhotoFraming.objects.create(
        profile=paul.crushprofile,
        photo_key=paul.crushprofile.photo_1.name,
        focus_x=30,
        focus_y=20,
    )
    app = _app(lea)

    (person,) = _get(app, event, "lobby").json()["people"]

    state = app.get(f"/en/events/{event.pk}/lobby/api/state/").json()
    (tile,) = state["roster"]
    assert person["handle"] == tile["handle"]
    assert person["photo"]["url"].endswith(tile["photo_url"])
    assert tile["photo_focus"] == "30% 20%"
    assert person["photo"]["focus"] == [30, 20]


def test_no_name_or_id_before_both_have_chosen(event, lea, paul):
    _post(paul, event, "signal", handle=_handle_of(lea, event))
    app = _app(lea)

    answer = _get(app, event, "lobby")

    assert answer.json()["interested"] == 1
    assert "Paul" not in answer.content.decode()
    assert f'"{paul.pk}"' not in answer.content.decode()
    sent = _post(paul, event, "signal", handle=_handle_of(lea, event))
    assert sent.json() == {"result": "duplicate", "firstName": None}
    mutual = _post(lea, event, "signal", handle=_handle_of(paul, event))
    assert mutual.json() == {"result": "mutual", "firstName": "Paul"}
    assert [m["firstName"] for m in _get(app, event, "lobby").json()["mutuals"]] == [
        "Paul"
    ]


def test_the_number_of_queries_does_not_grow_with_the_room(event, lea):
    app = _app(lea)

    def queries():
        with CaptureQueriesContext(
            connection,
        ) as captured:
            assert _get(app, event, "lobby").status_code == 200
        return len(captured)

    for name in ("ben", "marie"):
        _join(_person(name), event)
    queries()
    few = queries()
    for name in ("jean", "ana", "tim"):
        _join(_person(name), event)
    assert queries() == few


# --------------------------------------------------------------------------
# Signals, confirmations, report and block
# --------------------------------------------------------------------------


def test_three_signals_and_no_more(event, lea):
    people = [_person(name) for name in ("ben", "marie", "jean", "ana")]
    for person in people:
        _join(person, event)

    results = [
        _post(lea, event, "signal", handle=_handle_of(person, event)).json()["result"]
        for person in people
    ]

    assert results == ["sent", "sent", "sent", "quota_exhausted"]
    assert _get(_app(lea), event, "lobby").json()["signalsLeft"] == 0


@pytest.mark.parametrize("action", ["signal", "confirm", "report", "block"])
def test_someone_who_is_not_there(event, lea, action):
    if action == "confirm":
        _end_event(event)
    elsewhere = _person("elsewhere")
    other = _make_event()
    _join(elsewhere, other)
    for handle in ("nobody", _handle_of(elsewhere, other), 7, None):
        assert _post(lea, event, action, handle=handle).status_code == 404


def test_each_action_has_its_time(event, lea, paul):
    handle = _handle_of(paul, event)
    assert _post(lea, event, "confirm", handle=handle).status_code == 403
    _end_event(event)
    assert _post(lea, event, "signal", handle=handle).status_code == 403
    _end_event(event, hours_ago=49)
    for action in ("signal", "confirm", "report", "block"):
        assert _post(lea, event, action, handle=handle).status_code == 403
    assert not EventMeetSignal.objects.exists()
    assert not UserReport.objects.exists()


def test_reporting_a_photo_does_not_reveal_who_it_is(event, lea, paul):
    handle = _handle_of(paul, event)

    answer = _post(
        lea,
        event,
        "report",
        handle=handle,
        reason="fake_profile",
        details="Not them",
        alsoBlock=True,
    )

    assert answer.json() == {"result": "reported", "firstName": None}
    report = UserReport.objects.get()
    assert (report.reporter, report.reported_user) == (lea, paul)
    assert (report.reason, report.details) == ("fake_profile", "Not them")
    assert (report.source, report.source_id) == ("event_lobby", event.pk)
    # The list of blocked members shows names.
    assert not UserBlock.objects.exists()
    assert _post(lea, event, "block", handle=handle).status_code == 404


@pytest.mark.parametrize("how", ["report", "block"])
def test_blocking_someone_whose_name_is_known(event, lea, paul, how):
    rules.send_meet_signal(lea, event, _handle_of(paul, event))
    rules.send_meet_signal(paul, event, _handle_of(lea, event))

    answer = _post(lea, event, how, handle=_handle_of(paul, event), alsoBlock=True)

    assert answer.status_code == 200
    assert UserBlock.objects.filter(blocker=lea, blocked=paul).exists()
    lobby = _get(_app(lea), event, "lobby").json()
    assert (lobby["people"], lobby["mutuals"]) == ([], [])


# --------------------------------------------------------------------------
# A whole evening
# --------------------------------------------------------------------------


class Phone:
    """What a member's phone gets during an evening, step by step: the hints
    over the live connection and the lobby it asks for then."""

    def __init__(self, user, event):
        self.user, self.event = user, event
        self.steps, self.messages, self.groups = [], [], set()
        self.connection = EventLobbyConsumer()
        self.connection.channel_name = "phone"
        self.connection.channel_layer = self
        self.connection.scope = {
            "user": user,
            "url_route": {"kwargs": {"event_id": event.pk}},
        }
        self.connection.accept = AsyncMock()

        async def send_json(message):
            self.messages.append(json.loads(json.dumps(message)))

        self.connection.send_json = send_json
        async_to_sync(self.connection.connect)()
        self.connection.accept.assert_awaited()

    async def group_add(self, group, name):
        self.groups.add(group)

    def group_send(self, group, kind, data):
        if group in self.groups:
            handler = getattr(self.connection, kind.replace(".", "_"))
            async_to_sync(handler)({"data": data})

    def step(self, name, answer=None):
        self.steps.append(
            {
                "name": name,
                "messages": list(self.messages),
                "answer": answer and answer.json(),
                "lobby": _get(_app(self.user), self.event, "lobby").json(),
            }
        )
        self.messages.clear()


def test_the_evening_the_app_is_tested_with_looks_like_a_real_one(
    event, lea, paul, monkeypatch
):
    """The app's own tests play this evening. ``WRITE_APP_FIXTURES=1`` rewrites
    the file."""
    ana, marie, ben = (_person(name) for name in ("ana", "marie", "ben"))
    for user in (ana, marie):
        _join(user, event)
    low, high = ConfirmedEncounter.canonical_pair(lea, ana)
    ConfirmedEncounter.objects.create(
        user_low=low, user_high=high, created_from_event=event
    )
    phone = Phone(lea, event)
    monkeypatch.setattr(views_event_lobby, "_group_send", phone.group_send)

    def handle(user):
        return _handle_of(user, event)

    phone.step("open")
    _attend(ben, event)
    _get(_app(ben), event, "lobby")
    phone.step("someone arrives")
    _post(marie, event, "signal", handle=handle(lea))
    phone.step("someone is interested")
    phone.step("signal", _post(lea, event, "signal", handle=handle(paul)))
    _post(paul, event, "signal", handle=handle(lea))
    phone.step("both")
    phone.step("signal back", _post(lea, event, "signal", handle=handle(marie)))
    _end_event(event)
    phone.step("recap")
    phone.step("met", _post(lea, event, "confirm", handle=handle(ben)))
    _post(paul, event, "confirm", handle=handle(lea))
    phone.step("someone says so")
    phone.step("both met", _post(lea, event, "confirm", handle=handle(paul)))
    _end_event(event, hours_ago=49)
    phone.step("closed")

    seen = {
        step["name"]: (
            [message["type"] for message in step["messages"]],
            step["answer"] and step["answer"]["result"],
            step["lobby"]["kind"],
            step["lobby"].get("interested"),
        )
        for step in phone.steps
    }
    assert seen == {
        "open": ([], None, "live", 0),
        "someone arrives": (["joined"], None, "live", 0),
        "someone is interested": (["counter"], None, "live", 1),
        "signal": ([], "sent", "live", 1),
        "both": (["mutual"], None, "live", 1),
        "signal back": ([], "mutual", "live", 0),
        "recap": ([], None, "recap", 0),
        "met": ([], "confirmed", "recap", 0),
        "someone says so": (["counter"], None, "recap", 1),
        "both met": ([], "encounter", "recap", 0),
        "closed": ([], None, "closed", None),
    }
    _compare_with_the_apps_copy("lobby", phone.steps)
