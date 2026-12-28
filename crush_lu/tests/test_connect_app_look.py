"""The Connect Week pages and the chat list in the Flutter app's look
(crush_lu/STYLE.md, section 2c)."""

import re
from datetime import datetime, timedelta

import pytest
from django.utils import timezone, translation

from crush_lu.services.connect_cycle import (
    get_or_create_active_session,
    get_or_create_todays_cards,
)
from crush_lu.templatetags.chat_dates import chat_day, chat_time
from crush_lu.tests.test_connect_photo_viewer import publish_secondary_photos
from crush_lu.tests.test_connect_week_experience import (
    WEEK_HOME_URL,
    WEEK_REVIEW_URL,
    _answer_all,
    _make_cycle_user,
    _reviewable_session_with_card,
    _seed_cycle_pool,
    _set_gate_questions,
)
from crush_lu.tests.test_crush_connect import _login_eligible

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(settings):
    settings.CRUSH_CONNECT_LAUNCHED = True
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True


def _today(client):
    me = _make_cycle_user("look_me")
    for target in _seed_cycle_pool(me, n=2):
        _set_gate_questions(target)
    _login_eligible(client, me)
    cards = get_or_create_todays_cards(get_or_create_active_session(me))
    return client.get(WEEK_HOME_URL).content.decode(), cards


def test_the_swipe_questions_are_the_form_s_own(client):
    """The deck reads its questions from the form and answers its radios: one
    text per pair of radios, in the same order."""
    body, cards = _today(client)

    forms = re.findall(r'<form[^>]*x-data="connectGateCard".*?</form>', body, re.S)
    assert len(forms) == len(cards)
    for form in forms:
        texts = [match.start() for match in re.finditer("data-gate-text", form)]
        yes = [match.start() for match in re.finditer('value="yes" data-gate', form)]
        no = [match.start() for match in re.finditer('value="no" data-gate', form)]
        assert len(texts) == len(yes) == len(no) == 3
        assert sorted(texts + yes + no) == [
            position for group in zip(texts, yes, no) for position in group
        ]


def test_without_javascript_the_questions_are_a_plain_form(client):
    body, _ = _today(client)

    assert re.search(r'<div x-show="deckOpen" x-cloak>', body)
    form_list = re.search(r'<div x-show="listOpen"[^>]*>', body).group()
    assert "x-cloak" not in form_list


def test_review_shows_every_photo_of_a_member_in_one_strip(client):
    me = _make_cycle_user("look_review")
    target = _make_cycle_user("look_target")
    _, card = _reviewable_session_with_card(me, target)
    _answer_all(card)
    publish_secondary_photos(target)
    _login_eligible(client, me)

    body = client.get(WEEK_REVIEW_URL).content.decode()

    strip = body.split("data-gallery-strip>", 1)[1].split("data-gallery-dots", 1)[0]
    assert strip.count("<figure") == 3


@pytest.mark.parametrize(
    "language, today, friday, monday",
    [
        ("en", "Today", "Fri, 25 Dec", "Mon"),
        ("de", "Heute", "Fr, 25 Dez", "Mo"),
        ("fr", "Aujourd’hui", "ven, 25", "lun"),
    ],
)
def test_message_times_read_like_a_messenger(
    monkeypatch, language, today, friday, monday
):
    now = timezone.make_aware(datetime(2026, 12, 31, 19, 5))
    monkeypatch.setattr(timezone, "now", lambda: now)
    with translation.override(language):
        assert chat_day(now) == today
        assert chat_day(now - timedelta(days=6)).startswith(friday)
        assert chat_time(now) == "19:05"
        assert chat_time(now - timedelta(days=3)) == monday
        # A week ago the weekday would be today's: the date says it.
        assert re.match(r"24 \w", chat_time(now - timedelta(days=7)))
