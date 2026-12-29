"""The coaches' start page, inbox and lists of members in the member app
(``crush_lu/api_member_app_screens_coach.py``)."""

import json
import re
from datetime import timedelta

import pytest
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.models import (
    CallAttempt,
    CrushProfile,
    EventRegistration,
    ProfileSubmission,
)
from crush_lu.tests.test_coach_luxid_unmet import LuxidUnmetBase
from crush_lu.tests.test_member_app_booking import LANGUAGES, UA
from crush_lu.tests.test_member_app_screens import (
    _address,
    _app,
    _assert_page_says,
    _buttons,
    _get,
    _kind,
    _send,
    _tap,
    _words,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

START = "/en/coach/dashboard/"
INBOX = "/en/coach/queue/"
HUB = "/en/coach/verify/"
UNVERIFIED = "/en/coach/unverified/"
LUXID = "/en/coach/luxid-members/"
MEMBERS = "/en/coach/members/"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


def make_team():
    """Two coaches, an event, and the methods that make members."""
    # What its setUpClass does, without the transaction that stays open after it.
    Site.objects.get_or_create(id=1, defaults={"domain": "testserver", "name": "Test"})
    team = LuxidUnmetBase()
    team.setUp()
    return team


@pytest.fixture
def team():
    return make_team()


@pytest.fixture
def busy(team):
    """Every kind of member a coach finds in the lists."""
    now = timezone.now()
    phone = {"phone_verified": True, "phone_number": "+352691777001"}
    ana = team._profile("ana@example.com", name="Ana", **phone)
    phone["phone_number"] = "+352691777002"
    ben = team._profile(
        "ben@example.com", name="Ben", status="incomplete", photo=False, **phone
    )
    team._profile("cleo@example.com", name="Cleo", status="rejected")
    EventRegistration.objects.create(
        event=team.event, user=ana.user, status="confirmed"
    )
    phone["phone_number"] = "+352691777003"
    dora = team._profile("dora@example.com", name="Dora", **phone)
    review = ProfileSubmission.objects.create(
        profile=dora,
        coach=team.coach,
        status="pending",
        sla_deadline=now + timedelta(hours=5),
    )
    CallAttempt.objects.create(
        profile=ben, coach=team.coach, result="failed", failure_reason="no_answer"
    )
    phone["phone_number"] = "+352691777004"
    elsa = team._profile("elsa@example.com", name="Elsa", **phone)
    ProfileSubmission.objects.create(
        profile=elsa, coach=team.other_coach, status="pending"
    )
    met = team._member("Fred")
    ProfileSubmission.objects.create(
        profile=met, coach=team.coach, status="approved", reviewed_at=now
    )
    CrushProfile.objects.filter(pk=met.pk).update(
        event_languages=["en", "lu"], preferred_genders=["F"]
    )
    team._member("Gina", luxid=False)
    team.ana, team.ben, team.dora, team.elsa, team.met = ana, ben, dora, elsa, met
    team.review = review
    return team


def coach_page(team, path, language="en", but=(), signs="[✓✕] | ✓"):
    """The screen, which says nothing that the page does not say. The page has
    pictures for these ``signs``."""
    screen = _get(_app(team.coach_user), path, language)
    words = re.sub(signs, "", json.dumps(screen, ensure_ascii=False))
    _assert_page_says(team.coach_user, path, json.loads(words), language, but=but)
    return screen


def _text(screen):
    return " ".join(_words(screen["blocks"]))


# --------------------------------------------------------------------------
# Who may see these screens
# --------------------------------------------------------------------------


@pytest.mark.parametrize("path", [START, INBOX, HUB, UNVERIFIED, LUXID, MEMBERS])
def test_only_for_coaches(team, path):
    member = team._member("Mia").user
    answer = _get(_app(member), path)
    assert answer == {
        "path": "/en/dashboard/",
        "message": "You do not have coach access.",
    }
    assert Client(HTTP_USER_AGENT=UA["android"]).get(_address(path)).status_code == 401


# --------------------------------------------------------------------------
# The same words as the pages
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_start_page(busy, language):
    coach_page(busy, START, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_inbox(busy, language):
    coach_page(busy, INBOX, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_what_to_verify(busy, language):
    coach_page(busy, HUB, language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("query", ["", "?signal=not_called&sort=call", "?q=nobody"])
def test_members_who_are_not_verified(busy, query, language):
    coach_page(busy, UNVERIFIED + query, language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("query", ["", "?q=nobody", "?show=new"])
def test_luxid_members(busy, query, language):
    coach_page(busy, LUXID + query, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_my_members(busy, language):
    coach_page(busy, MEMBERS, language)


# --------------------------------------------------------------------------
# What a coach can do there
# --------------------------------------------------------------------------


def _find(app, screen, button, **answers):
    action = _buttons(screen)[button]
    return _send(app, action["send"], {**action["data"], **answers})["path"]


def test_choose_which_members_to_see(busy):
    app = _app(busy.coach_user)
    screen = _get(app, UNVERIFIED)
    path = _find(app, screen, "Apply", q="Ana")
    assert path.startswith(UNVERIFIED + "?")
    names = [panel["title"] for panel in _kind(_get(app, path), "panel")]
    assert names == ["Ana"]


def test_log_a_call_from_the_list(busy):
    app = _app(busy.coach_user)
    path = UNVERIFIED + "?q=Ana"
    answer = _tap(app, _get(app, path), "Reached")
    assert answer["message"] == "Call with Ana logged."
    assert answer["path"].startswith(UNVERIFIED)
    assert CallAttempt.objects.filter(profile=busy.ana, result="success").exists()


def test_take_a_member_from_the_list(busy):
    app = _app(busy.coach_user)
    answer = _tap(app, _get(app, UNVERIFIED + "?q=Ana"), "Take & review")
    assert answer["path"] == f"/en/coach/verify/{busy.ana.pk}/"


def test_log_a_welcome_call(busy):
    app = _app(busy.coach_user)
    _tap(app, _get(app, LUXID), "Reached")
    assert CallAttempt.objects.filter(profile=busy.met, result="success").exists()
    assert "Fred" not in _text(_get(app, LUXID))


def test_the_first_tab_of_a_coach(busy):
    home = _app(busy.coach_user).get("/api/app/v1/home/").json()
    assert home["member"]["isCoach"] is True
    assert home["coachBadge"] == 1
    home = _app(busy.met.user).get("/api/app/v1/home/").json()
    assert home["member"]["isCoach"] is False
