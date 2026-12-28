"""Where coaches practise in the member app
(``crush_lu/api_member_app_screens_coach_rehearsal.py``)."""

import json
import os
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models.crush_cache import CacheHunt, CacheTeamMember, CacheTeamProgress
from crush_lu.tests.test_cache_rehearsal import (
    _make_coach,
    _make_custom_hunt,
    _make_user,
)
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

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

HUNTS = "/en/coach/cache-rehearsal/"
QUIZ = "/en/coach/quiz-rehearsal/"
START = "/en/coach/dashboard/"


@pytest.fixture(autouse=True)
def app_on(settings, monkeypatch):
    cache.clear()
    monkeypatch.setenv("DJANGO_ENV", "staging")
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_CACHE_ENABLED = True
    # The quiz would close the connection the test runs on.
    monkeypatch.setattr("channels.db.close_old_connections", lambda *a, **kw: None)


@pytest.fixture
def coach():
    return _make_coach("walker")


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def test_only_on_the_test_server(coach, monkeypatch):
    monkeypatch.delenv("DJANGO_ENV")
    for path in (HUNTS, QUIZ):
        assert _post(_app(coach), path).status_code == 404


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_way_there_from_the_start_page(coach, language):
    screen = _get(_app(coach), START, language)
    [practice] = [
        block
        for block in _kind(screen, "links")
        if block["items"][0]["path"].endswith("/coach/playground/")
    ]
    _assert_page_says(coach, START, {"blocks": [practice]}, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_courses_say_what_the_page_says(coach, language):
    _make_custom_hunt(coach)
    _get(_app(coach), HUNTS)
    _play(coach)
    yesterday = timezone.now() - timedelta(days=1)
    CacheTeamProgress.objects.update(started_at=yesterday)
    screen = _get(_app(coach), HUNTS, language)
    assert _kind(screen, "panel")
    _assert_page_says(coach, HUNTS, screen, language)


@pytest.mark.parametrize("flag", ["off", "iphone"])
def test_why_a_course_cannot_be_played(coach, settings, flag):
    platform = "android"
    if flag == "off":
        settings.CRUSH_CACHE_ENABLED = False
    else:
        platform = "ios"
    app = _app(coach, platform)
    screen = _get(app, HUNTS)
    assert _kind(screen, "card")
    assert "Play solo" not in _buttons(screen)
    _assert_page_says(coach, HUNTS, screen, platform=platform)


def _play(coach):
    app = _app(coach)
    [panel, *_others] = _kind(_get(app, HUNTS), "panel")
    return _tap(app, panel, "Play solo")


def test_playing_a_course_again_and_again(coach):
    answer = _play(coach)
    team = CacheTeamMember.objects.get().team
    event = team.hunt.event_id
    assert answer["path"] == f"/en/events/{event}/cache/play/"
    app = _app(coach)
    [panel, *_others] = _kind(_get(app, HUNTS), "panel")
    assert team.join_code in _text(panel)
    answer = _tap(app, panel, "Reset my run")
    assert answer["message"] == "Your run has been reset to Station 1."
    answer = _tap(app, panel, "Team Lobby")
    assert answer["path"] == f"/en/events/{event}/cache/?view=lobby"


def test_the_practice_quiz_opens_its_panel(coach):
    path = _get(_app(coach), QUIZ)["path"]
    assert path.endswith("/quiz/coach/")
    assert _get(_app(coach), path)["title"] == "Quiz Host Panel"


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_walk_with_eight_phones(coach, language):
    start = _get(_app(coach), START)
    answer = _tap(_app(coach), start, "Private Christmas rehearsal · 8 players")
    hunt = CacheHunt.objects.get(rotation_mode=True)
    assert answer["path"] == f"/en/events/{hunt.event_id}/cache/coach/"

    guest = _make_user("guest")
    path = f"/en/cache/rehearsal/{hunt.event_id}/"
    app = _app(guest)
    screen = _get(app, path, language)
    _assert_page_says(guest, path, screen, language)
    [asked] = _kind(_get(app, path), "form")
    wrong = _send(app, asked["submit"]["send"], {"code": "0000000000"})
    assert _kind(wrong["screen"], "form")[0]["error"].startswith("Unable to join.")
    right = {"code": hunt.event.invitation_code}
    answer = _send(app, asked["submit"]["send"], right)
    assert answer["path"] == f"/en/events/{hunt.event_id}/cache/"
    screen = _get(app, path, language)
    assert not _kind(screen, "form")
    _assert_page_says(guest, path, screen, language)


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(coach):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    _get(_app(coach), HUNTS)
    _play(coach)
    current = {"cacheTests": {"path": HUNTS, "screen": _get(_app(coach), HUNTS)}}
    _tap(
        _app(coach),
        _get(_app(coach), START),
        "Private Christmas rehearsal · 8 players",
    )
    path = f"/en/cache/rehearsal/{CacheHunt.objects.get(rotation_mode=True).event_id}/"
    guest = _app(_make_user("guest"))
    current["cacheJoin"] = {"path": path, "screen": _get(guest, path)}
    fixture = APP_FIXTURES / "coach_rehearsal.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
