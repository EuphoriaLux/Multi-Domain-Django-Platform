"""The coach playground in the member app
(``crush_lu/api_member_app_screens_coach_playground.py``)."""

import json
import os
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import User

from crush_lu.models import PlaygroundMail
from crush_lu.services import playground_cast as cast
from crush_lu.services import playground_practice as practice
from crush_lu.services import playground_sso as sso
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _buttons,
    _get,
    _kind,
    _post,
    _send,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page
from crush_lu.tests.test_playground_practice import (  # noqa: F401
    _coach,
    staging,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
    pytest.mark.usefixtures("staging"),
]

PLAYGROUND = "/en/coach/playground/"
BACK = "/en/playground/back-to-coach/"


@pytest.fixture
def team(settings):
    settings.MEMBER_APP_API_ENABLED = True
    coach = _coach()
    return SimpleNamespace(coach=coach, coach_user=coach.user, app=_app(coach.user))


@pytest.fixture
def playing(team):
    """A coach with a practice member, the test members and an email."""
    cast.seed_cast(team.coach, download=False)
    team.member = practice.apply_preset(team.coach, "connect_ready")
    PlaygroundMail.objects.create(
        recipient=team.member,
        subject="Your ticket",
        body_text="Here it is: https://testserver/en/events/\nSee https://example.com/",
    )
    return team


def _tap(team, button, answers=None):
    action = _buttons(_get(team.app, PLAYGROUND))[button]
    return _send(team.app, action["send"], {**action["data"], **(answers or {})})


def _who(app):
    return User.objects.get(pk=app.session["_auth_user_id"])


def _practice_card(app):
    cards = app.get("/api/app/v1/home/").json()["cards"]
    return next((card for card in cards if card["key"] == "practice"), None)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_first_visit_says_what_the_page_says(team, language):
    coach_page(team, PLAYGROUND, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_page_with_a_practice_member(playing, language):
    # Its ticks are words here.
    screen = coach_page(playing, PLAYGROUND, language, signs="(?!)")
    assert len(_kind(screen, "form")) == 2


def test_no_playground_on_crush_lu(team, monkeypatch):
    monkeypatch.delenv("DJANGO_ENV")
    for path in (PLAYGROUND, BACK):
        address = path.replace("/en/", "/api/app/v1/screens/")
        assert team.app.get(address).status_code == 404


def test_starting_with_a_scenario(team):
    answer = _tap(
        team, "Create my practice member", {"preset": "luxid_ready", "gender": "M"}
    )
    assert answer["message"] == (
        "Your practice member is ready. Switch to it on your phone."
    )
    member = practice.live_practice_link(team.coach_user).user
    assert member.crushprofile.gender == "M"


def test_a_test_member_does_what_it_is_told(playing):
    other = cast.cast_queryset().exclude(first_name="Sam").first()
    key = other.playground_account.persona_key
    answer = _tap(playing, "Sends me a request", {"cast": key})
    assert answer["message"].startswith(f"{other.first_name} sent your practice")
    answer = _tap(playing, "Accepts my request", {"cast": key})
    assert "There is no pending request" in answer["message"]


def test_the_links_of_an_email(playing):
    (mail,) = [
        block
        for block in _kind(_get(playing.app, PLAYGROUND), "fold")
        if block["title"].startswith("Your ticket")
    ]
    (block,) = _kind(mail, "tools")
    assert [link["path"] for link in block["actions"]] == [
        "/en/events/",
        "https://example.com/",
    ]


def test_playing_the_member_and_coming_back(playing):
    assert _practice_card(playing.app) is None
    answer = _tap(playing, "Switch to my practice member")
    assert answer["otherMember"]
    assert _who(playing.app) == playing.member

    card = _practice_card(playing.app)
    assert (card["title"], card["text"]) == (
        "Practice member of Ana",
        "nothing here is real",
    )
    back = card["actions"][0]
    assert back["button"] == "Back to coach"
    answer = playing.app.post(back["send"], {}, content_type="application/json")
    assert answer.json()["otherMember"]
    assert _who(playing.app) == playing.coach_user
    assert _practice_card(playing.app) is None


def test_no_way_back_without_having_come(playing):
    app = _app(playing.member)
    assert _practice_card(app)["actions"] == []
    answer = _send(app, BACK)
    assert not answer.get("otherMember")
    assert answer["message"].startswith("This session cannot switch back.")
    assert _who(app) == playing.member


def test_what_a_practice_member_may_not_do(playing):
    app = _app(playing.member)
    path = "/en/account/delete-profile/"
    refusal = "This is a practice member, so that action is switched off."
    assert _get(app, path) == {"path": "/en/dashboard/", "message": refusal}
    answer = _post(app, path, {"confirm": True})
    assert (answer.status_code, answer.json()["message"]) == (409, refusal)
    assert User.objects.filter(pk=playing.member.pk, is_active=True).exists()


def test_a_sign_in_of_last_week_does_not_count(playing, monkeypatch):
    monkeypatch.setattr(sso, "consumer_enabled", lambda: True)
    screen = _get(playing.app, PLAYGROUND)
    assert "Please sign in with crush.lu again to use the playground." in _words(
        screen["blocks"]
    )
    assert _tap(playing, "Sign in with crush.lu")["signedOut"]
    assert "_auth_user_id" not in playing.app.session


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(playing):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    current = {
        "playground": {"path": PLAYGROUND, "screen": _get(playing.app, PLAYGROUND)}
    }
    fixture = APP_FIXTURES / "coach_playground.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
