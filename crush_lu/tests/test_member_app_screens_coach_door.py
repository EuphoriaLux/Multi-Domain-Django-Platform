"""The check-in at the door in the member app
(``crush_lu/api_member_app_screens_coach_door.py``)."""

import base64
import json
import os
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from crush_lu.models import QuizEvent
from crush_lu.models.quiz import QuizTable, QuizTableMembership
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _address,
    _app,
    _buttons,
    _get,
    _kind,
    _post,
    _tap,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team
from crush_lu.tests.test_member_app_screens_coach_events import book, make_event
from crush_lu.views_ticket import _generate_checkin_token

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def door():
    """A quiz night that begins: one is here, one is expected, one walks in."""
    team = make_team()
    now = timezone.now()
    event = make_event(team, date_time=now + timedelta(minutes=20))
    quiz = QuizEvent.objects.create(
        event=event, created_by=team.coach_user, num_tables=2
    )
    tables = [
        QuizTable.objects.create(quiz=quiz, table_number=number) for number in (1, 2)
    ]
    team.here = book(
        team, event, "Ana", status="attended", checked_in_at=now, payment_confirmed=True
    )
    QuizTableMembership.objects.create(table=tables[1], user=team.here.user)
    team.here.user.crushprofile.is_approved = True
    team.here.user.crushprofile.save()
    team.expected = book(team, event, "Ben")
    team.walk_in = book(team, event, "Dan", status="waitlist")
    team.event = event
    team.path = f"/en/coach/events/{event.pk}/checkin/"
    team.app = _app(team.coach_user)
    return team


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def _seat(registration):
    registration.refresh_from_db()
    return registration


def _code(registration, host="testserver"):
    token = _generate_checkin_token(registration)
    return f"http://{host}/api/events/checkin/{registration.pk}/{token}/"


# --------------------------------------------------------------------------
# The same words as the page
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_words_of_the_page(door, language):
    # The page's script writes these.
    signs = ["♀ 0 / 0 · ♂ 1 / 2 · ⚧ 0 / 0"]
    room = {"en": "In the room", "de": "Im Raum", "fr": "Dans la salle"}[language]
    tables = [f"{word} 2" for word in ("Table", "Tisch")]
    tables += [f"{word} 1" for word in ("Table", "Tisch")]
    coach_page(
        door,
        door.path,
        language,
        but=[f"{room}: {signs[0]}", "Thermal", *tables],
    )


def test_only_for_coaches(door):
    member = _app(door.expected.user)
    assert _get(member, door.path)["path"] == "/en/dashboard/"
    answer = _post(member, _address(door.path), {"code": _code(door.expected)})
    assert answer.status_code == 409
    assert _seat(door.expected).status == "confirmed"


# --------------------------------------------------------------------------
# Tickets in front of the camera
# --------------------------------------------------------------------------


def test_scan_a_ticket(door):
    answer = _post(door.app, _address(door.path), {"code": _code(door.expected)}).json()
    assert answer["message"].startswith("Ben has been checked in! → Table ")
    seat = _seat(door.expected)
    assert seat.status == "attended"
    # Printed where the coach turned the printer on.
    assert answer["print"]["isAsked"] is False
    assert base64.b64decode(answer["print"]["data"])

    screen = _get(door.app, door.path)
    newest = _kind(screen, "panel")[0]
    assert newest["title"].startswith("Ben ♂")

    answer = _post(door.app, _address(door.path), {"code": _code(door.expected)}).json()
    assert answer["message"].startswith("Ben was already checked in.")


@pytest.mark.parametrize(
    "code",
    [
        "https://example.com/api/events/checkin/1/x/",
        "http://test.crush.lu/api/events/checkin/1/x/",
        "http://testserver/en/events/1/",
        "http://testserver/api/events/checkin/1/x/../../../other/",
        "http://[broken/",
        "WIFI:T:WPA;S:Atmos;;",
        "",
    ],
)
def test_another_code(door, code):
    answer = _post(door.app, _address(door.path), {"code": code})
    assert answer.status_code == 409
    assert answer.json()["message"] == "This QR code is not a Crush.lu ticket."


def test_a_ticket_that_is_not_genuine(door):
    code = f"http://testserver/api/events/checkin/{door.expected.pk}/1:1:nonsense/"
    answer = _post(door.app, _address(door.path), {"code": code})
    assert answer.status_code == 409
    assert _seat(door.expected).status == "confirmed"


# --------------------------------------------------------------------------
# By hand
# --------------------------------------------------------------------------


def _guest(screen, name):
    """The line of a guest in the list."""
    [found] = _kind(screen, "search")
    [line] = [item for item in found["items"] if name in item["words"]]
    return {**line, "blocks": [line["block"]]}


def test_check_in_and_undo(door):
    screen = _get(door.app, door.path)
    line = _guest(screen, "Ben")
    assert line["isOpen"] is True
    assert door.expected.user.email in line["words"]
    assert _tap(door.app, line, "Check In")["message"].startswith("Ben has been")
    assert _seat(door.expected).status == "attended"

    line = _guest(_get(door.app, door.path), "Ben")
    assert line["isOpen"] is False
    question = _buttons(line)["Undo"]["question"]
    assert question["text"].startswith("Undo this check-in?")
    _tap(door.app, line, "Undo")
    assert _seat(door.expected).status == "confirmed"


def test_the_photo_is_of_somebody_else(door):
    line = _guest(_get(door.app, door.path), "Ana")
    answer = _tap(door.app, line, "Photo mismatch")
    assert answer["message"] == "Verification rejected for Ana (photo mismatch)."
    line = _guest(_get(door.app, door.path), "Ana")
    assert "Not approved yet" in json.dumps(line)
    _tap(door.app, line, "Approve profile")
    door.here.user.crushprofile.refresh_from_db()
    assert door.here.user.crushprofile.is_approved


def test_cash_at_the_door(door):
    line = _guest(_get(door.app, door.path), "Ben")
    assert "Unpaid · €12.00" in json.dumps(line, ensure_ascii=False)
    answer = _tap(door.app, line, "Mark paid (cash)")
    assert answer["message"] == "Cash payment recorded for Ben."
    assert answer["path"] == door.path
    assert _seat(door.expected).payment_confirmed
    assert "Unpaid" not in json.dumps(_get(door.app, door.path))


def test_a_guest_from_the_waitlist(door):
    screen = _get(door.app, door.path)
    waiting = _kind(screen, "fold")[-1]
    assert waiting["title"] == "Waitlist · 1"
    waiting = {"blocks": [waiting]}
    answer = _tap(door.app, waiting, "Check in")
    assert answer["message"].startswith("Dan promoted from the waitlist")
    assert answer["print"]["isAsked"] is False
    assert _seat(door.walk_in).status == "attended"


# --------------------------------------------------------------------------
# The printer
# --------------------------------------------------------------------------


def test_print_again_and_try_the_printer(door):
    screen = _get(door.app, door.path)
    answer = _tap(door.app, _guest(screen, "Ana"), "Print")
    assert answer["print"]["isAsked"] is True
    [printer] = _kind(screen, "ticketPrinter")
    answer = _post(door.app, printer["test"]["send"]).json()
    assert base64.b64decode(answer["print"]["data"])


def test_no_printer_on_an_iphone(door):
    screen = _get(_app(door.coach_user, "ios"), door.path)
    assert _kind(screen, "ticketPrinter") == []
    assert "Print" not in _buttons(screen)


# --------------------------------------------------------------------------
# A full house
# --------------------------------------------------------------------------


def test_the_screen_asks_no_more_for_more_guests(door):
    def questions():
        with CaptureQueriesContext(
            connection,
        ) as asked:
            _get(door.app, door.path)
        return len(asked)

    questions()
    few = questions()
    for number in range(5):
        book(door, door.event, f"Guest{number}", checkin_token=f"t{number}")
    assert questions() <= few + 5


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(door):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    screen = _get(door.app, door.path)
    tried = _post(door.app, _kind(screen, "ticketPrinter")[0]["test"]["send"])
    scanned = _post(door.app, _address(door.path), {"code": _code(door.expected)})
    answers = [scanned.json(), tried.json()]
    for answer in answers:
        # A whole ticket is long.
        answer["print"]["data"] = "G0AB"
    current = {"checkIn": {"path": door.path, "screen": screen, "answers": answers}}
    fixture = APP_FIXTURES / "coach_door.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
