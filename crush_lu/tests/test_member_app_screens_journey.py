"""Journeys, gifts and the Advent calendar in the member app
(``crush_lu/api_member_app_screens_journey.py``)."""

import json
import os
import re
from datetime import date, datetime
from datetime import timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.utils import translation
from django.utils.translation import gettext as _

from crush_lu.api_member_app_screens_journey import _day_as_asked
from crush_lu.models import (
    AdventDoor,
    AdventDoorContent,
    AdventProgress,
    ChallengeAttempt,
    ChapterProgress,
    JourneyChallenge,
    JourneyConfiguration,
    JourneyGift,
    JourneyProgress,
    JourneyReward,
    QRCodeToken,
    RewardProgress,
)
from crush_lu.tests.test_crush_connect import _make_user
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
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
from crush_lu.tests.test_pending_member_photos import _jpeg
from crush_lu.tests.test_ux_wave4_advent import DEC_5, NOW, make_advent_user

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

JOURNEY = "/en/journey/"
SELECT = "/en/journey/select/"
MAP = "/en/journey/wonderland/"
CERTIFICATE = "/en/journey/certificate/"
ADVENT = "/en/advent/"
SCANNER = "/en/advent/qr-scanner/"
# The page has these beside the words, in elements of their own, and the app
# writes some of them where the page has a drawing.
SIGNS = re.compile("[🗺🔊✨💫💕💖💜💌🎉🏆🔒💎💡📜🎬🎙🎵📷📸🖼🎁🎄📝🧩❄✅✓•\ufe0f]")


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def ben():
    return _make_user(username="ben", gender="M", preferred_genders=["F"])


@pytest.fixture
def lea():
    return _make_user(username="lea", gender="F", preferred_genders=["M"])


def _gift(sender, **more):
    return JourneyGift.objects.create(
        sender=sender,
        recipient_name="Lea",
        date_first_met=date(2024, 2, 14),
        location_first_met="Luxembourg City",
        sender_message="For you.",
        **more,
    )


@pytest.fixture
def journey(ben, lea):
    """The six chapters of a gift that Lea has claimed."""
    _gift(ben).claim(lea)
    return JourneyConfiguration.objects.get(journey_type="wonderland")


def _chapter(number):
    return f"/en/journey/chapter/{number}/"


def _path(thing):
    if isinstance(thing, JourneyReward):
        return f"/en/journey/reward/{thing.pk}/"
    return f"{_chapter(thing.chapter.chapter_number)}challenge/{thing.pk}/"


def _challenge(journey, kind):
    return JourneyChallenge.objects.filter(
        chapter__journey=journey, challenge_type=kind
    ).first()


def _open(journey, up_to):
    """The chapters before ``up_to`` are done, and that one was looked at."""
    progress = JourneyProgress.objects.get_or_create(
        journey=journey, user=journey.special_experience.linked_user
    )[0]
    for chapter in journey.chapters.filter(chapter_number__lte=up_to):
        ChapterProgress.objects.update_or_create(
            journey_progress=progress,
            chapter=chapter,
            defaults={"is_completed": chapter.chapter_number < up_to},
        )
    return progress


def _field(screen, name="answer"):
    return next(
        field
        for form in _kind(screen, "form")
        for section in form["sections"]
        for field in section["fields"]
        if field["name"] == name
    )


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def _assert_says(user, path, screen, language="en", but=()):
    plain = json.loads(SIGNS.sub("", json.dumps(screen, ensure_ascii=False)))
    for card in _kind(plain, "panel"):
        card["title"] = re.sub(r"^\d\. ", "", card["title"])
    for tile in (tile for tiles in _kind(plain, "tiles") for tile in tiles["items"]):
        tile["label"] = ""
    _assert_page_says(user, path, plain, language, but=(*but, "answer", ""))


def _answer(challenge):
    with translation.override("en"):
        return _answer_in_english(JourneyChallenge.objects.get(pk=challenge.pk))


def _answer_in_english(challenge):
    kind = challenge.challenge_type
    if kind == "open_text":
        return "Something longer than ten letters."
    if kind == "timeline_sort":
        return challenge.correct_answer.split(",")
    if kind == "word_scramble":
        return challenge.options.get("answer") or challenge.correct_answer
    if kind in ("multiple_choice", "would_you_rather"):
        return challenge.correct_answer or next(iter(challenge.options))
    return challenge.correct_answer


# --------------------------------------------------------------------------
# The journeys of a member
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("path", [SELECT, MAP, _chapter(1), ADVENT, SCANNER])
def test_who_has_no_journey(lea, path, language):
    screen = _get(_app(lea), path, language)
    _assert_says(lea, path, screen, language)
    assert _kind(screen, "notice")


def test_a_journey_for_somebody_else(journey, ben):
    app = _app(ben)
    reward = JourneyReward.objects.first()
    paths = [MAP, _chapter(1), _path(_challenge(journey, "riddle")), _path(reward)]
    for path in paths:
        assert "don't have a journey yet" in _text(_get(app, path))


def test_the_only_journey_opens_by_itself(journey, lea):
    assert _get(_app(lea), JOURNEY)["path"] == MAP


@pytest.mark.parametrize("language", LANGUAGES)
def test_more_than_one_journey(journey, lea, language):
    JourneyConfiguration.objects.create(
        special_experience=journey.special_experience,
        journey_type="custom",
        journey_name="Another one",
        total_chapters=2,
        is_active=True,
    )
    app = _app(lea)
    screen = _get(app, SELECT, language)
    _assert_says(lea, SELECT, screen, language)
    panels = _kind(_get(app, SELECT), "panel")
    paths = [_kind(panel, "buttons")[0]["actions"][0]["path"] for panel in panels]
    assert any("/chapter/1/?journey_id=" in path for path in paths)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_map_says_what_the_page_says(journey, lea, language):
    _open(journey, 3)
    screen = _get(_app(lea), MAP, language)
    _assert_says(lea, MAP, screen, language)
    assert len(_kind(screen, "panel")) == 6


# --------------------------------------------------------------------------
# Chapters and challenges
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("number", [1, 6])
def test_a_chapter_says_what_the_page_says(journey, lea, number, language):
    _open(journey, number)
    app, path = _app(lea), _chapter(number)
    _assert_says(lea, path, _get(app, path, language), language)
    ChapterProgress.objects.update(is_completed=True)
    done = _get(app, path, language)
    _assert_says(lea, path, done, language)
    assert bool(_kind(done, "links")) == (number == 1)


def test_a_chapter_that_is_still_closed(journey, lea):
    _open(journey, 1)
    answer = _get(_app(lea), _chapter(2))
    assert answer["path"] == JOURNEY
    assert "complete Chapter 1 first" in answer["message"]


KINDS = [
    "multiple_choice",
    "open_text",
    "riddle",
    "timeline_sort",
    "word_scramble",
    "would_you_rather",
]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("kind", KINDS)
def test_a_challenge_says_what_the_page_says(journey, lea, kind, language):
    challenge = _challenge(journey, kind)
    _open(journey, challenge.chapter.chapter_number)
    app, path = _app(lea), _path(challenge)
    _assert_says(lea, path, _get(app, path, language), language)
    _send(app, path, {"answer": _answer(challenge)})
    after = _get(app, path, language)
    _assert_says(lea, path, after, language)
    assert not _kind(after, "form")


def test_a_whole_journey(journey, lea, settings):
    """Every chapter, every challenge and the question at the end."""
    settings.JOURNEY_NOTIFICATION_EMAIL = "team@example.com"
    app = _app(lea)
    _get(app, MAP)
    for chapter in journey.chapters.order_by("chapter_number"):
        path = _chapter(chapter.chapter_number)
        assert "Next Chapter" not in _buttons(_get(app, path))
        for challenge in chapter.challenges.all():
            screen = _get(app, _path(challenge))
            assert _field(screen)
            answer = _send(app, _path(challenge), {"answer": _answer(challenge)})
            assert "Points Earned:" in _text(answer["screen"]), challenge
            assert _buttons(answer["screen"])["Continue"]["path"] == path
        assert "Chapter Complete!" in _text(_get(app, path))
    progress = JourneyProgress.objects.get(user=lea)
    assert (progress.current_chapter, progress.is_completed) == (7, False)

    last = _get(app, _chapter(6))
    assert _tap(app, last, "Yes, let's see where this goes 💫")["message"]
    progress.refresh_from_db()
    assert (progress.final_response, progress.is_completed) == ("yes", True)
    assert len(mail.outbox) == 1
    assert "You chose:" in _text(_get(app, _chapter(6)))
    assert "View Your Certificate" in _buttons(_get(app, MAP))
    assert "Lea" in _text(_get(app, CERTIFICATE)) or lea.first_name


def test_the_last_question_is_not_answered_too_early(journey, lea):
    _open(journey, 6)
    answer = _post(_app(lea), _chapter(6), {"response": "yes"})
    assert answer.status_code == 409
    assert "complete Chapter 6 first" in answer.json()["message"]


def test_a_wrong_answer_and_the_hints(journey, lea):
    challenge = _challenge(journey, "riddle")
    challenge.hint_1, challenge.hint_1_cost = "It has two numbers.", 20
    challenge.options = {}
    challenge.save()
    _open(journey, challenge.chapter.chapter_number)
    app, path = _app(lea), _path(challenge)
    wrong = _send(app, path, {"answer": "nothing"})["screen"]
    assert "Not quite right" in _field(wrong)["error"]
    assert _field(wrong)["value"] == "nothing"
    assert _field(_send(app, path, {"answer": " "})["screen"])["error"]

    screen = _get(app, path)
    assert "It has two numbers." not in _text(screen)
    shown = _tap(app, screen, "💡 Hint 1 (-20 pts)")["screen"]
    assert "It has two numbers." in _text(shown)
    assert "It has two numbers." in _text(_get(app, path))
    assert f"💎 {challenge.points_awarded - 20} Points" in _text(shown)
    assert ChallengeAttempt.objects.get(is_correct=False, hints_used=[1])
    assert _post(app, path, {"hint_number": 9}).status_code == 409


def test_an_order_that_is_wrong_stays(journey, lea):
    challenge = _challenge(journey, "timeline_sort")
    _open(journey, challenge.chapter.chapter_number)
    app, path = _app(lea), _path(challenge)
    field = _field(_get(app, path))
    assert field["kind"] == "order"
    assert sorted(field["value"]) == [option["value"] for option in field["options"]]
    order = _answer(challenge)[::-1]
    wrong = _field(_send(app, path, {"answer": order})["screen"])
    assert wrong["value"] == order and "rearranging" in wrong["error"]


def test_nothing_chosen_or_too_little_written(journey, lea):
    app = _app(lea)
    _open(journey, 6)
    for kind, answer, error in (
        ("multiple_choice", "", "Select an Answer First"),
        ("would_you_rather", "", "Select Your Choice First"),
        ("open_text", "Yes", "Write at least 10 characters"),
    ):
        path = _path(_challenge(journey, kind))
        shown = _send(app, path, {"answer": answer})["screen"]
        assert error in _field(shown)["error"]
    assert _post(app, path, {"answer": 7}).status_code == 400


def test_mixing_the_letters(journey, lea):
    challenge = _challenge(journey, "word_scramble")
    _open(journey, challenge.chapter.chapter_number)
    app = _app(lea)
    screen = _get(app, _path(challenge))
    mixed = _tap(app, screen, "Shuffle")["screen"]
    [_question, before], [_question, after] = (
        [block["text"] for block in _kind(each, "heading")][:2]
        for each in (screen, mixed)
    )
    assert sorted(before.replace(" ", "")) == sorted(after.replace(" ", ""))


@pytest.mark.parametrize(
    ("pattern", "sent"),
    [
        (None, "14/02/2024"),
        ("DD.MM.YYYY", "14.02.2024"),
        ("MM/DD/YYYY", "02/14/2024"),
        ("DD-MM-YYYY", "14-02-2024"),
    ],
)
def test_a_day_is_sent_as_the_challenge_wants_it(pattern, sent):
    assert _day_as_asked("2024-02-14", pattern) == sent


def test_a_riddle_that_asks_for_a_day(journey, lea):
    challenge = _challenge(journey, "riddle")
    challenge.options, challenge.correct_answer = {"input_type": "date"}, "14/02/2024"
    challenge.save()
    _open(journey, challenge.chapter.chapter_number)
    app, path = _app(lea), _path(challenge)
    assert _field(_get(app, path))["kind"] == "date"
    solved = _send(app, path, {"answer": "2024-02-14"})["screen"]
    assert solved["title"] == "Correct!"


# --------------------------------------------------------------------------
# Rewards
# --------------------------------------------------------------------------


def _reward(journey, kind, **more):
    ChapterProgress.objects.update(is_completed=True)
    return JourneyReward.objects.create(
        chapter=journey.chapters.get(chapter_number=1),
        reward_type=kind,
        title="A reward",
        message="Some words.\nAnd more.",
        **more,
    )


def _upload(name):
    return SimpleUploadedFile(name, _jpeg().read() if name[-3:] == "jpg" else b"x")


REWARDS = {
    "poem": {"audio_file": "song.mp3"},
    "voice_message": {"audio_file": "voice.mp3"},
    "video_message": {"video_file": "film.mp4"},
    "photo_slideshow": {"photo": "one.jpg"},
    "future_letter": {
        "photo": "one.jpg",
        "audio_file": "song.mp3",
        "video_file": "film.mp4",
    },
    "certificate": {},
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("has_files", [True, False])
@pytest.mark.parametrize("kind", sorted(REWARDS))
def test_a_reward_says_what_the_page_says(journey, lea, kind, has_files, language):
    _open(journey, 2)
    files = REWARDS[kind] if has_files else {}
    reward = _reward(
        journey, kind, **{field: _upload(name) for field, name in files.items()}
    )
    screen = _get(_app(lea), _path(reward), language)
    # The day of a letter is written in English on the page.
    today = [b["text"] for b in _kind(screen, "text") if kind == "future_letter"][:1]
    _assert_says(lea, _path(reward), screen, language, but=today)
    shown = {block["type"] for block in _kind(screen, "media")}
    shown |= {"photo" for _picture in _kind(screen, "picture")}
    wanted = {"audio_file": "audio", "video_file": "video", "photo": "photo"}
    assert shown == {wanted[field] for field in files}


def test_a_reward_before_the_chapter_is_done(journey, lea):
    _open(journey, 1)
    reward = JourneyReward.objects.filter(chapter__chapter_number=1).first()
    answer = _get(_app(lea), _path(reward))
    assert answer["path"] == _chapter(1)
    assert "Complete all challenges" in answer["message"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_photo_puzzle_says_what_the_page_says(journey, lea, language):
    _open(journey, 2)
    reward = _reward(journey, "photo_reveal", photo=_upload("one.jpg"))
    screen = _get(_app(lea), _path(reward), language)
    # The page counts points and pieces with a script.
    _assert_says(lea, _path(reward), screen, language, but=("0 Points", "0%"))


def test_opening_the_pieces_of_a_photo(journey, lea):
    progress = _open(journey, 2)
    progress.total_points = 60
    progress.save()
    reward = _reward(journey, "photo_reveal", photo=_upload("one.jpg"))
    app, path = _app(lea), _path(reward)
    [puzzle] = _kind(_get(app, path), "puzzle")
    assert puzzle["pieces"] == [False] * 16
    action = puzzle["action"]
    assert "-50 points" in _send(app, action["send"], {"piece_index": 3})["message"]
    screen = _get(app, path)
    assert _kind(screen, "puzzle")[0]["pieces"].index(True) == 3
    assert "10 Points" in _text(screen)
    refused = _post(app, action["send"], {"piece_index": 4})
    assert refused.status_code == 409
    assert "Not enough points" in refused.json()["message"]
    RewardProgress.objects.update(unlocked_pieces=list(range(16)))
    assert "Download Photo" in _buttons(_get(app, path))


def test_a_puzzle_without_a_photo(journey, lea):
    _open(journey, 2)
    screen = _get(_app(lea), _path(_reward(journey, "photo_reveal")))
    assert not _kind(screen, "puzzle")


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_certificate(journey, lea, language):
    assert "unlock your certificate" in _get(_app(lea), CERTIFICATE)["message"]
    progress = _open(journey, 6)
    progress.is_completed, progress.completed_at = True, DEC_5
    progress.total_time_seconds = 7300
    progress.save()
    screen = _get(_app(lea), CERTIFICATE, language)
    _assert_says(lea, CERTIFICATE, screen, language)


# --------------------------------------------------------------------------
# A journey as a gift
# --------------------------------------------------------------------------


def _claim(gift):
    return f"/en/journey/gift/{gift.gift_code}/claim/"


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_gift_says_what_the_page_says(ben, lea, language):
    path = _claim(_gift(ben))
    screen = _get(_app(lea), path, language)
    _assert_says(lea, path, screen, language)


@pytest.mark.parametrize("status", ["claimed", "expired"])
@pytest.mark.parametrize("language", LANGUAGES)
def test_a_gift_that_is_gone(ben, lea, status, language):
    path = _claim(_gift(ben, status=status))
    screen = _get(_app(lea), path, language)
    _assert_says(lea, path, screen, language)


def test_claiming_a_gift(ben, lea):
    gift, app = _gift(ben), _app(lea)
    landing = _claim(gift).replace("claim/", "")
    answer = _tap(app, _get(app, landing), "Claim Your Journey")
    assert (answer["path"], bool(answer["message"])) == (MAP, True)
    assert len(_kind(_get(app, MAP), "panel")) == 6
    assert _get(app, landing)["path"] == MAP


def test_a_gift_for_somebody_else_is_closed(ben, lea):
    gift, app = _gift(ben), _app(lea)
    with patch(
        "crush_lu.notification_service.notify_gift_reported", return_value=1
    ) as notify:
        answer = _tap(app, _get(app, _claim(gift)), "This isn't for me / Report")
    assert "now closed" in answer["message"]
    assert notify.called
    gift.refresh_from_db()
    assert gift.status == JourneyGift.Status.EXPIRED


# --------------------------------------------------------------------------
# The Advent calendar
# --------------------------------------------------------------------------


@pytest.fixture
def advent():
    """On 5 December: one door is open, three can be opened, one has a lock."""
    test = SimpleNamespace(client=Client())
    make_advent_user(test)
    with patch(NOW, return_value=DEC_5):
        yield test


def _door(number):
    return f"/en/advent/door/{number}/"


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_calendar_says_what_the_page_says(advent, language):
    app = _app(advent.user)
    screen = _get(app, ADVENT, language)
    _assert_says(advent.user, ADVENT, screen, language)
    [tiles] = _kind(screen, "tiles")
    tones = [tile["tone"] for tile in tiles["items"]]
    assert tones == ["done", "open", "open", "locked", "open", "locked", "locked"]
    lock, later = tiles["items"][3], tiles["items"][5]
    assert (lock["path"], later["path"]) == (f"/{language}/advent/qr-scanner/", None)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_calendar_before_december(advent, language):
    november = datetime(2024, 11, 5, 12, 0, tzinfo=dt_timezone.utc)
    with patch(NOW, return_value=november):
        screen = _get(_app(advent.user), ADVENT, language)
        _assert_says(advent.user, ADVENT, screen, language)
        assert _get(_app(advent.user), _door(2))["path"] == ADVENT
    assert len(_kind(screen, "tiles")[0]["items"]) == 24


DOORS = sorted(kind for kind, _name in AdventDoor.CONTENT_TYPES)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", ["empty", "plain", "gift", "found"])
@pytest.mark.parametrize("kind", DOORS)
def test_a_door_says_what_the_page_says(advent, kind, state, language):
    door = AdventDoor.objects.get(door_number=2)
    AdventDoor.objects.filter(pk=door.pk).update(
        content_type=kind, qr_mode="none" if state in ("empty", "plain") else "bonus"
    )
    AdventDoorContent.objects.filter(door=door).delete()
    if state != "empty":
        AdventDoorContent.objects.create(
            door=door,
            title="Behind the door",
            message="Some words.",
            photo=_upload("one.jpg"),
            gift_hint="It is small.",
            gift_location_clue="Under the bed.",
            bonus_content="One more thing.",
        )
    app = _app(advent.user)
    _get(app, ADVENT)
    if state == "found":
        AdventProgress.objects.get().record_qr_scan(2)
    assert "Door 2!" in _text(_get(app, _door(2)))
    screen = _get(app, _door(2), language)
    # The page has a button for the scanner on the calendar only, and nothing
    # above the bonus of a photo.
    with translation.override(language):
        added = [_("Scan QR Code"), kind == "photo" and _("Bonus Unlocked!")]
    _assert_says(advent.user, _door(2), screen, language, but=added)
    assert ("One more thing." in _text(screen)) == (state == "found")


def test_a_door_with_a_lock(advent):
    app = _app(advent.user)
    answer = _get(app, _door(4))
    assert answer["path"] == ADVENT and "Scan the QR code" in answer["message"]

    token = QRCodeToken.objects.create(
        door=AdventDoor.objects.get(door_number=4), user=advent.user
    ).token
    wrong = _send(app, SCANNER, {"code": "https://example.com/"})["screen"]
    assert _field(wrong, "code")["error"] == "Invalid QR code."
    for code in (str(token), f"https://crush.lu/de/advent/qr/{token}/"):
        answer = _send(app, SCANNER, {"code": code})
        assert answer["path"] == f"/en/advent/qr/{token}/"
    answer = _get(app, answer["path"])
    assert (answer["path"], "unlocked" in answer["message"]) == (_door(4), True)
    assert _get(app, _door(4))["blocks"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_scanner_says_what_the_page_says(advent, language):
    screen = _get(_app(advent.user), SCANNER, language)
    # The button on the page is a drawing.
    send = {"en": "Continue", "de": "Weiter", "fr": "Continuer"}[language]
    _assert_says(advent.user, SCANNER, screen, language, but=(send, "code"))
    assert _kind(screen, "scanner")


# --------------------------------------------------------------------------
# For the app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(
    journey, lea, ben, advent
):
    screens = {}

    def keep(name, user, path, *sent):
        app = _app(user)
        screens[name] = {
            "path": path,
            "screen": _get(app, path),
            "answers": [_post(app, path, data).json() for data in sent],
        }

    _open(journey, 3)
    riddle, order = (_challenge(journey, k) for k in ("riddle", "timeline_sort"))
    choice = _challenge(journey, "multiple_choice")
    keep("journeyMap", lea, MAP)
    keep("chapter", lea, _chapter(1))
    keep("riddle", lea, _path(riddle), {"answer": "x"}, {"hint_number": 1})
    keep("choice", lea, _path(choice), {"answer": _answer(choice)})
    keep("timeline", lea, _path(order), {"answer": _answer(order)[::-1]})
    JourneyProgress.objects.update(total_points=100)
    puzzle = _reward(journey, "photo_reveal", photo=_upload("one.jpg"))
    keep("puzzle", lea, _path(puzzle), {"piece_index": 0})
    letter = {"photo": "one.jpg", "audio_file": "song.mp3", "video_file": "film.mp4"}
    letter = {field: _upload(name) for field, name in letter.items()}
    keep("letter", lea, _path(_reward(journey, "future_letter", **letter)))
    keep("gift", ben, _claim(_gift(lea)))
    keep("advent", advent.user, ADVENT)
    AdventDoorContent.objects.create(
        door=AdventDoor.objects.get(door_number=2),
        title="Behind the door",
        message="Some words.",
        photo=_upload("one.jpg"),
    )
    keep("door", advent.user, _door(2))
    keep("scanner", advent.user, SCANNER, {"code": "x"})

    file = APP_FIXTURES / "journey.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
