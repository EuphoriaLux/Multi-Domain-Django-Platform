"""How a coach hosts a quiz night in the member app
(``crush_lu/api_member_app_screens_coach_host.py``)."""

import json
import os
import re

import pytest
from django.core.cache import cache

from crush_lu import api_member_app_screens_coach_host as host_screen
from crush_lu.models import EventRegistration
from crush_lu.models.quiz import QuizEvent, QuizTableMembership, TableRoundScore
from crush_lu.services.quiz_answers import submit_table_answer
from crush_lu.services.quiz_rotation import assign_table_on_checkin
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _member, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_evening import _evening, _guest
from crush_lu.tests.test_member_app_screens import (
    _app,
    _assert_page_says,
    _buttons,
    _get,
    _kind,
    _post,
    _send,
    _tap,
    _words,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


class Layer:
    """Keeps what goes to the phones, the pages and the big screen."""

    def __init__(self):
        self.sent = []

    async def group_send(self, group, message):
        # As over the wire.
        self.sent.append((group, json.loads(json.dumps(message))))

    def take(self):
        sent, self.sent = self.sent, []
        return [message["type"].removeprefix("quiz.") for _group, message in sent]


@pytest.fixture(autouse=True)
def room(settings, monkeypatch):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    monkeypatch.setattr("channels.db.close_old_connections", lambda *a, **kw: None)
    layer = Layer()
    monkeypatch.setattr(host_screen, "get_channel_layer", lambda: layer)
    return layer


class Host:
    """Somebody who hosts a quiz with the app."""

    def __init__(self, event_type="quiz_night"):
        self.user = _member("host")
        self.quiz, self.guests = _evening(self.user, event_type)
        self.path = f"/en/events/{self.quiz.event_id}/quiz/coach/"
        self.app = _app(self.user)

    def screen(self, language="en"):
        return _get(self.app, self.path, language)

    def tap(self, button):
        """Returns what the host is told."""
        return _tap(self.app, self.screen(), button)["message"]

    def has(self, button):
        return button in _buttons(self.screen())

    def text(self):
        return " ".join(_words(self.screen()["blocks"]))

    def tables(self):
        [board] = _kind(self.screen(), "scores")
        return board["tables"]

    def score(self, *correct):
        """One table after the other."""
        for index, is_correct in enumerate(correct):
            [board] = _kind(self.screen(), "scores")
            action = board["action"]
            data = {"table_id": board["tables"][index]["id"], "is_correct": is_correct}
            _send(self.app, action["send"], {**action["data"], **data})

    def reach(self, stage):
        if stage == "draft":
            return
        self.tap("Start Quiz")
        if stage == "question":
            return self.score(True)
        if stage == "paused":
            return self.tap("Pause")
        self.score(True, False)
        if stage == "scored":
            return None
        self.tap("Next Question")
        self.score(True, True)
        self.tap("Next Question")
        if stage == "break":
            return None
        self.tap("Rotate Tables")
        if stage == "finished":
            self.tap("End Quiz")
        return None


@pytest.fixture
def host():
    return Host()


@pytest.fixture
def parents():
    """An evening with table answers and no points."""
    return Host("single_parents")


def _quiz(host):
    return QuizEvent.objects.get(pk=host.quiz.pk)


# --------------------------------------------------------------------------
# Who may host, and what they read
# --------------------------------------------------------------------------


def test_only_for_who_hosts(host):
    guest = _app(host.guests["lea"])
    assert _post(guest, host.path, {"action": "start_quiz"}).status_code == 404
    assert _quiz(host).status == "draft"


def _without_numbers(value):
    if isinstance(value, dict):
        return {key: _without_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_numbers(item) for item in value]
    if not isinstance(value, str):
        return value
    value = re.sub(r"BONUS x2|(\b[QT]|#|\b)\d+[s.]?( / \d+)?|[▶✓📌🔄]", "", value)
    parts = [part.strip() for part in value.split(" · ")]
    return " · ".join(filter(None, parts))


def _assert_panel(host, language, *but):
    """The page writes the numbers in its script, and what is asked now."""
    screen = _without_numbers(host.screen(language))
    question = [
        *("What is the capital of Luxembourg?", "Luxembourg City"),
        *("Wie heißt die Hauptstadt von Luxemburg?", "Luxemburg-Stadt"),
    ]
    _assert_page_says(host.user, host.path, screen, language, but=[*question, *but])


STAGES = ["draft", "question", "scored", "break", "paused", "finished"]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("stage", STAGES)
def test_the_panel_says_what_the_page_says(host, stage, language):
    host.reach(stage)
    _assert_panel(host, language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("stage", ["draft", "question", "shown", "finished"])
def test_an_evening_without_points_says_what_its_page_says(parents, stage, language):
    if stage != "draft":
        parents.tap("Start the evening")
    if stage == "shown":
        _answer(parents, "lea", "A picnic")
        parents.tap("Show answers on the screen")
    if stage == "finished":
        parents.tap("End the evening")
    _assert_panel(parents, language, "A picnic")


def test_the_question_in_the_language_of_the_host(host):
    host.reach("question")
    words = " ".join(_words(host.screen("de")["blocks"]))
    assert "Wie heißt die Hauptstadt von Luxemburg?" in words
    assert "Luxemburg-Stadt" in words
    assert "Aufwärmen" in words


# --------------------------------------------------------------------------
# A whole evening
# --------------------------------------------------------------------------


def test_an_evening_from_start_to_end(host, room):
    host.tap("Start Quiz")
    assert room.take() == ["status", "question"]
    assert not host.has("Next Question")
    host.score(True, False)
    assert room.take() == [
        "table_scored",
        "table_scored",
        "reveal_scores",
        "leaderboard",
    ]
    assert [table["isCorrect"] for table in host.tables()] == [True, False]
    host.tap("Next Question")
    assert room.take() == ["question"]
    # The guests see a gap in this one.
    assert "paradise" in host.text()

    host.score(True, True)
    room.take()
    # The guests still look at the result.
    assert not host.has("Rotate Tables")
    host.tap("Next Question")
    assert room.take() == ["status"]
    assert "Round Complete!" in host.text()
    assert not host.has("Next Question")
    assert not _kind(host.screen(), "scores")
    host.tap("Rotate Tables")
    assert room.take() == ["rotate"]

    host.tap("Next Question")
    [film] = _kind(host.screen(), "quizMedia")
    assert film["media"]["kind"] == "video"
    assert "BONUS x2" in host.text()
    host.score(True, True)
    host.tap("Next Question")
    assert _quiz(host).status == "finished"
    assert "Quiz Complete!" in host.text()
    assert not host.has("End Quiz")

    host.tap("Reopen Quiz")
    assert _quiz(host).status == "paused"
    host.tap("Resume Quiz")
    host.tap("End Quiz")
    room.take()
    host.tap("Reset Quiz (clears scores)")
    assert "status" in room.take()
    assert _quiz(host).status == "draft"
    assert not TableRoundScore.objects.filter(quiz=host.quiz).exists()


def test_the_break_comes_after_every_round_again(host):
    """Also after a rehearsal of the same quiz."""
    host.reach("break")
    host.tap("End Quiz")
    host.tap("Reset Quiz (clears scores)")
    host.tap("Start Quiz")
    host.score(True, True)
    host.tap("Next Question")
    host.score(True, True)
    assert host.has("Next Question")
    assert not host.has("Rotate Tables")


def test_nobody_learns_a_score_before_the_last_table(host):
    host.reach("question")
    first, second = host.tables()
    assert (first["isScored"], first["isCorrect"]) == (True, None)
    assert (second["isScored"], second["isCorrect"]) == (False, None)
    page = host.app.get(host.path, headers={"User-Agent": "Mozilla/5.0"})
    for table in (first, second):
        assert table["yes"] in page.content.decode()
        assert table["no"] in page.content.decode()


def test_the_last_table_is_held_on_every_screen(host, room):
    host.reach("question")
    room.take()
    [board] = _kind(host.screen(), "scores")
    data = {
        **board["action"]["data"],
        "table_id": board["tables"][1]["id"],
        "is_correct": True,
        "seconds": 3,
    }
    _send(host.app, board["action"]["send"], {**data, "action": "hold_score"})
    [(group, message)] = room.sent
    assert group == f"quiz_{host.quiz.pk}_host"
    assert message["data"] == {
        "table_id": data["table_id"],
        "question_id": data["question_id"],
        "active": True,
        "seconds": 3,
        "is_correct": True,
    }
    room.take()
    _send(host.app, board["action"]["send"], {**data, "action": "cancel_hold"})
    assert room.sent[0][1]["data"]["active"] is False
    assert TableRoundScore.objects.filter(quiz=host.quiz).count() == 1


def test_what_is_too_late_is_said(host):
    """Another host was faster."""
    before = host.screen()
    host.tap("Start Quiz")
    said = _tap(host.app, before, "Start Quiz")["message"]
    assert said
    assert _quiz(host).status == "active"
    assert _send(host.app, host.path, {"action": "make_tea"})["message"] is None


# --------------------------------------------------------------------------
# An evening without points
# --------------------------------------------------------------------------


def _answer(evening, name, text):
    question = _quiz(evening).get_current_question()
    submit_table_answer(evening.quiz.pk, evening.guests[name].pk, question.pk, text)


def test_the_answers_of_the_tables(parents, room):
    parents.tap("Start the evening")
    assert "They appear here as they come in." in parents.text()
    assert not _kind(parents.screen(), "scores")
    # That is only for quiz nights.
    assert "Correct Answer" not in parents.text()
    _answer(parents, "lea", "A picnic")
    room.take()
    assert "A picnic" in parents.text()
    parents.tap("Show answers on the screen")
    assert room.take() == ["answers_shown"]
    parents.tap("Back to the question on the screen")
    assert room.take() == ["answers_shown"]
    parents.tap("Next Question")
    # The last question of the round, and not over yet.
    assert parents.has("Next Question")
    assert not parents.has("Rotate Tables")
    parents.tap("Next Question")
    assert "Rotate the tables, then start the next theme." in parents.text()
    parents.tap("Rotate Tables")
    assert _quiz(parents).get_round_number() == 1


# --------------------------------------------------------------------------
# Who sits where
# --------------------------------------------------------------------------


def _late(host, name="mona", gender="F"):
    """A guest who came in without getting a table."""
    return _guest(name, gender, host.quiz.event)


def test_a_table_for_who_has_none(host):
    mona = _late(host)
    screen = host.screen()
    [seat] = _kind(screen, "form")
    [section] = seat["sections"]
    who, where = section["fields"]
    assert [option["label"] for option in who["options"]] == ["Mona · 🔄 Rotator"]
    assert [option["value"] for option in where["options"]] == ["1", "2"]
    data = {**seat["submit"]["data"], "user_id": who["value"], "table_number": "2"}
    _send(host.app, seat["submit"]["send"], data)
    membership = QuizTableMembership.objects.get(user=mona)
    assert membership.table.table_number == 2
    assert not _kind(host.screen(), "form")
    refused = _post(host.app, seat["submit"]["send"], data)
    assert refused.status_code == 409


def test_fewer_tables_after_no_shows(host):
    quiz = _quiz(host)
    quiz.num_tables = 3
    quiz.save()
    quiz.ensure_tables()
    for name, gender in (("tim", "M"), ("mona", "F")):
        assign_table_on_checkin(quiz, _late(host, name, gender))
    for name in ("lea", "jean"):
        user = host.guests[name]
        EventRegistration.objects.filter(user=user).update(status="no_show")
        QuizTableMembership.objects.filter(user=user).delete()
        quiz.rotation_schedule.filter(user=user).delete()

    shown = _tap(host.app, host.screen(), "Consolidate Tables (after no-shows)")
    screen = shown["screen"]
    [plan] = _kind(screen, "form")
    [section] = plan["sections"]
    assert section["title"].startswith("Reduce 3 → 2 tables.")
    # Nothing has changed yet.
    assert _quiz(host).num_tables == 3
    data = {field["name"]: field["value"] for field in section["fields"]}
    assert data
    _send(host.app, plan["submit"]["send"], {**plan["submit"]["data"], **data})
    assert _quiz(host).num_tables == 2


def test_no_table_too_many(host):
    shown = _tap(host.app, host.screen(), "Consolidate Tables (after no-shows)")
    words = " ".join(_words(shown["screen"]["blocks"]))
    assert "Tables are already consolidated." in words


def test_an_empty_table_can_go(host):
    quiz = _quiz(host)
    quiz.num_tables = 3
    quiz.save()
    quiz.ensure_tables()
    rows = [row for block in _kind(host.screen(), "rows") for row in block["items"]]
    [(row, action)] = [
        (row, action)
        for row in rows
        for action in row["actions"]
        if action["button"] == "Dissolve table"
    ]
    assert row["title"] == "Table 3"
    _send(host.app, action["send"], action["data"])
    assert quiz.tables.count() == 2


# --------------------------------------------------------------------------
# Practising, on the test server
# --------------------------------------------------------------------------


def test_practising_on_the_test_server_only(host, settings, room):
    settings.DEBUG = False
    assert not host.has("Rehearsal: add 8 test guests")
    guests = {"action": "rehearsal_guests"}
    assert _post(host.app, host.path, guests).status_code == 409
    settings.DEBUG = True
    host.tap("Rehearsal: add 8 test guests")
    seated = QuizTableMembership.objects.filter(table__quiz=host.quiz)
    assert seated.values("user").distinct().count() == 12
    host.tap("Start Quiz")
    host.tap("Rehearsal: reset and re-seat")
    assert _quiz(host).status == "draft"


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(host):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    current = {}

    def keep(name):
        current[name] = {"path": host.path, "screen": host.screen()}

    _late(host)
    keep("hostDraft")
    host.reach("question")
    keep("hostQuestion")
    host.score(True, False)
    keep("hostScored")
    host.tap("Next Question")
    host.score(True, True)
    host.tap("Next Question")
    keep("hostBreak")
    host.tap("End Quiz")
    keep("hostFinished")
    fixture = APP_FIXTURES / "coach_host.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
