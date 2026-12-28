"""How a coach sets up a quiz in the member app
(``crush_lu/api_member_app_screens_coach_quiz.py``)."""

import json
import os
from io import BytesIO

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image

from crush_lu.models.quiz import QuizEvent, QuizQuestion, QuizRound
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _buttons,
    _get,
    _kind,
    _tap,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team
from crush_lu.tests.test_member_app_screens_coach_events import make_event

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

# The page has tabs for the languages of a round's title, and "seconds" in a corner.
TITLES = r" \((EN|DE|FR|seconds|Sekunden|secondes)\)"
# The page has these in its script.
HINTS = ["Choice text...", "Antworttext...", "Texte du choix..."]


@pytest.fixture(autouse=True)
def app_on(settings, tmp_path):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def empty():
    """An event without a quiz."""
    team = make_team()
    team.event = make_event(team, title="Pub Quiz")
    team.path = f"/en/coach/events/{team.event.pk}/quiz/config/"
    team.app = _app(team.coach_user)
    return team


@pytest.fixture
def quiz(empty):
    """Two rounds, the first with a question of each type."""
    empty.quiz = QuizEvent.objects.create(
        event=empty.event, created_by=empty.coach_user, num_tables=3
    )
    empty.quiz.ensure_tables()
    empty.round = QuizRound.objects.create(
        quiz=empty.quiz, title_en="Sights", title_de="Orte", sort_order=1
    )
    QuizRound.objects.create(
        quiz=empty.quiz, title_en="Songs", sort_order=2, is_bonus=True
    )
    empty.question = QuizQuestion.objects.create(
        round=empty.round,
        text_en="Which river flows through the Grund?",
        text_de="Welcher Fluss fließt durch den Grund?",
        choices_en=[
            {"text": "Alzette", "is_correct": True},
            {"text": "Moselle", "is_correct": False},
            {"text": "Sauer", "is_correct": False},
        ],
        sort_order=1,
    )
    QuizQuestion.objects.create(
        round=empty.round,
        question_type="true_false",
        text_en="The Gëlle Fra holds a crown",
        choices_en=[
            {"text": "True", "is_correct": False},
            {"text": "False", "is_correct": True},
        ],
        media_kind="video",
        media_url="https://www.youtube.com/watch?v=abc",
        sort_order=2,
    )
    QuizQuestion.objects.create(
        round=empty.round,
        question_type="open_ended",
        text_en="Name three bridges",
        correct_answer_en="Any three",
        sort_order=3,
    )
    return empty


def _address(team, *parts):
    return "/".join([team.path.rstrip("/"), *map(str, parts), ""])


def _new_question(team):
    return _address(team, "round", team.round.pk, "question", "add")


def _questions(team):
    return team.round.questions.order_by("sort_order")


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def _fields(screen):
    [asked] = _kind(screen, "form")
    return {
        field["name"]: field
        for section in asked["sections"]
        for field in section["fields"]
    }


def _sent(team, screen, file=None, **answers):
    """The form on the screen as the app sends it, with these ``answers``."""
    [asked] = _kind(screen, "form")
    data = {name: field["value"] for name, field in _fields(screen).items()}
    data = {**asked["submit"]["data"], **data, **answers}
    if file:
        del data["media_file"]
        body = {"data": json.dumps(data), "media_file": file}
        return team.app.post(asked["submit"]["send"], body).json()
    return team.app.post(
        asked["submit"]["send"], data, content_type="application/json"
    ).json()


def _choice(is_correct=False, **texts):
    return {"isCorrect": is_correct, "texts": {"en": "", "de": "", "fr": "", **texts}}


def _picture(name="bridge.png"):
    file = BytesIO()
    Image.new("RGB", (8, 8), "purple").save(file, "PNG")
    # The app does not say what it is.
    return SimpleUploadedFile(name, file.getvalue(), "application/octet-stream")


# --------------------------------------------------------------------------
# The same words as the pages
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("status", ["none", "draft", "active", "paused", "finished"])
def test_the_words_of_the_setup(quiz, status, language):
    if status == "none":
        quiz.quiz.delete()
    else:
        QuizEvent.objects.update(status=status)
    coach_page(quiz, quiz.path, language, signs=r"[✅❌] |(?<=\")\d\. ")


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_words_of_the_forms(quiz, language):
    for path in (
        _address(quiz, "round", "add"),
        _address(quiz, "round", quiz.round.pk, "edit"),
        _new_question(quiz),
        *(_address(quiz, "question", q.pk, "edit") for q in _questions(quiz)),
    ):
        coach_page(quiz, path, language, but=HINTS, signs=TITLES)


def test_only_for_coaches(quiz):
    member = quiz._member("Mia").user
    for path in (quiz.path, _new_question(quiz)):
        answer = _get(_app(member), path)
        assert answer["message"] == "You do not have coach access."


# --------------------------------------------------------------------------
# The quiz
# --------------------------------------------------------------------------


def test_create_a_quiz(empty):
    screen = _get(empty.app, empty.path)
    refused = _sent(empty, screen, num_tables="1")
    assert refused["message"] == "Number of tables is required (minimum 2)."
    assert not QuizEvent.objects.exists()

    answer = _sent(empty, screen, num_tables="4")
    assert answer["message"] == "Quiz created for this event."
    assert answer["path"] == empty.path
    screen = _get(empty.app, empty.path)
    assert "No rounds yet." in _text(screen)
    assert _fields(screen)["num_tables"]["value"] == "4"

    answer = _sent(empty, screen, num_tables="6")
    assert answer["message"] == "Table count updated to 6."
    assert QuizEvent.objects.get().num_tables == 6


def test_delete_from_a_quiz(quiz):
    songs = _kind(_get(quiz.app, quiz.path), "panel")[1]
    assert _buttons(songs)["Delete"]["question"] == {
        "title": "Delete",
        "text": "Sure?",
        "yes": "Yes",
    }
    assert _tap(quiz.app, songs, "Delete")["message"] == "Round deleted."
    [sights] = _kind(_get(quiz.app, quiz.path), "panel")
    [listed] = _kind(sights, "rows")
    first = {**listed["items"][0], "kind": "row"}
    answer = _tap(quiz.app, {"blocks": [first]}, "Delete")
    assert answer["message"] == "Question deleted."
    assert _questions(quiz).count() == 2

    QuizEvent.objects.update(status="active")
    assert "Delete" not in _buttons(_get(quiz.app, quiz.path))


# --------------------------------------------------------------------------
# Rounds and questions
# --------------------------------------------------------------------------


def test_add_and_change_a_round(quiz):
    screen = _get(quiz.app, _address(quiz, "round", "add"))
    refused = _sent(quiz, screen)
    assert _kind(refused["screen"], "form")[0]["error"] == (
        "Round title is required in at least one language."
    )
    answer = _sent(quiz, screen, title_fr="Vins", time_per_question="45", is_bonus=True)
    assert (answer["message"], answer["path"]) == ("Round added.", quiz.path)
    added = QuizRound.objects.last()
    assert (added.title_fr, added.time_per_question, added.is_bonus) == (
        "Vins",
        45,
        True,
    )

    edit = _address(quiz, "round", added.pk, "edit")
    answer = _sent(quiz, _get(quiz.app, edit), is_bonus=False, sort_order="7")
    assert answer["message"] == "Round updated."
    added.refresh_from_db()
    assert (added.title_fr, added.sort_order, added.is_bonus) == ("Vins", 7, False)


def test_ask_with_choices(quiz):
    screen = _get(quiz.app, _new_question(quiz))
    assert _fields(screen)["choices"]["value"] == [_choice(), _choice()]
    assert _kind(_sent(quiz, screen)["screen"], "form")[0]["error"] == (
        "Question text is required in at least one language."
    )
    choices = [_choice(en="Red"), _choice(en="Blue", de="Blau")]
    refused = _sent(quiz, screen, text_en="Which colour?", choices=choices)
    assert _kind(refused["screen"], "form")[0]["error"] == (
        "At least one choice must be marked as correct."
    )
    choices = [_choice(en="Red"), _choice(True, de="Blau")]
    refused = _sent(quiz, screen, text_en="Which colour?", choices=choices)
    assert _kind(refused["screen"], "form")[0]["error"] == (
        "Please provide answer choices in at least one language."
    )

    choices = [_choice(en="Red", de="Rot"), _choice(True, en="Blue", de="Blau")]
    answer = _sent(quiz, screen, text_en="Which colour?", points="5", choices=choices)
    assert (answer["message"], answer["path"]) == ("Question added.", quiz.path)
    added = _questions(quiz).last()
    assert (added.points, added.choices_de) == (
        5,
        [{"text": "Rot", "is_correct": False}, {"text": "Blau", "is_correct": True}],
    )
    # French guests get another language, not two empty buttons.
    assert added.choices_fr == []


def test_a_language_without_choices_on_the_website(quiz):
    empty = json.dumps(
        [{"text": "", "isCorrect": False}, {"text": "", "isCorrect": True}]
    )
    browser = Client()
    browser.force_login(quiz.coach_user)
    question = _address(quiz, "question", quiz.question.pk, "edit")
    choices = [
        {"text": "Alzette", "isCorrect": True},
        {"text": "Our", "isCorrect": False},
    ]
    response = browser.post(
        question,
        {
            "question_type": "multiple_choice",
            "text_en": "Which river?",
            "choices_json_en": json.dumps(choices),
            "choices_json_de": empty,
            "choices_json_fr": empty,
        },
    )
    assert response.status_code == 302
    quiz.question.refresh_from_db()
    assert [choice["text"] for choice in quiz.question.choices_en] == ["Alzette", "Our"]
    assert (quiz.question.choices_de, quiz.question.choices_fr) == ([], [])


def test_change_a_question(quiz):
    screen = _get(quiz.app, _address(quiz, "question", quiz.question.pk, "edit"))
    asked = _fields(screen)
    assert asked["choices"]["value"] == [
        _choice(True, en="Alzette"),
        _choice(en="Moselle"),
        _choice(en="Sauer"),
    ]
    answer = _sent(
        quiz, screen, question_type="true_false", correct_answer="false", sort_order="9"
    )
    assert answer["message"] == "Question updated."
    quiz.question.refresh_from_db()
    assert quiz.question.sort_order == 9
    assert quiz.question.choices_fr == [
        {"text": "True", "is_correct": False},
        {"text": "False", "is_correct": True},
    ]
    screen = _get(quiz.app, _address(quiz, "question", quiz.question.pk, "edit"))
    assert _fields(screen)["correct_answer"]["value"] == "false"

    answer = _sent(
        quiz, screen, question_type="open_ended", correct_answer_de="Die Alzette"
    )
    quiz.question.refresh_from_db()
    assert (quiz.question.correct_answer_de, quiz.question.choices_en) == (
        "Die Alzette",
        [],
    )


def test_a_picture_with_a_question(quiz):
    path = _address(quiz, "question", quiz.question.pk, "edit")
    screen = _get(quiz.app, path)
    refused = _sent(quiz, screen, media_kind="image")
    assert _kind(refused["screen"], "form")[0]["error"].startswith("Upload a file")

    # The name says what it is.
    refused = _sent(quiz, screen, _picture("bridge.mp4"), media_kind="image")
    assert "does not match" in _kind(refused["screen"], "form")[0]["error"]

    answer = _sent(
        quiz, screen, _picture(), media_kind="image", media_description="A bridge"
    )
    assert answer["message"] == "Question updated."
    quiz.question.refresh_from_db()
    assert quiz.question.media_file.name.endswith(".png")
    # The other answers came along.
    assert len(quiz.question.choices_en) == 3

    screen = _get(quiz.app, path)
    [shown] = _kind(screen, "picture")
    assert shown["text"] == "A bridge"
    assert quiz.question.media_file.url in shown["url"]
    answer = _sent(quiz, screen, media_kind="none", media_clear=True)
    quiz.question.refresh_from_db()
    assert not quiz.question.media_file


def test_a_film_from_elsewhere(quiz):
    screen = _get(quiz.app, _address(quiz, "question", quiz.question.pk, "edit"))
    film = {"media_kind": "video", "media_source_choice": "external"}
    refused = _sent(quiz, screen, **film, media_url="https://example.com/film")
    assert _kind(refused["screen"], "form")[0]["error"].startswith("External media")
    answer = _sent(quiz, screen, **film, media_url="https://youtu.be/abc")
    assert answer["message"] == "Question updated."
    quiz.question.refresh_from_db()
    assert quiz.question.media_url == "https://youtu.be/abc"


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(quiz):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    songs = quiz.quiz.rounds.last()
    paths = {
        "quizSetup": quiz.path,
        "quizRound": _address(quiz, "round", songs.pk, "edit"),
        "quizQuestion": _address(quiz, "question", quiz.question.pk, "edit"),
    }
    current = {
        name: {"path": path, "screen": _get(quiz.app, path)}
        for name, path in paths.items()
    }
    quiz.quiz.delete()
    current["quizNone"] = {"path": quiz.path, "screen": _get(quiz.app, quiz.path)}
    fixture = APP_FIXTURES / "coach_quiz.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
