"""Coach Picks and the review of Crush Sparks in the member app
(``crush_lu/api_member_app_screens_coach_picks.py``)."""

import json
import os
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    ConnectCoachPick,
    CrushProfile,
    CrushSpark,
    EventRegistration,
    PremiumMembership,
    Trait,
)
from crush_lu.services.crush_connect import propose_coach_pick
from crush_lu.tests.test_crush_connect import (
    _coach_for,
    _grant_consent,
    _make_user,
    _set_gate_questions,
)
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _buttons,
    _get,
    _kind,
    _send,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

CURATION = "/en/coach/connect/"
SPARKS = "/en/coach/sparks/"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


def _answer(app, path, button, answers):
    """A button below a form."""
    action = _buttons(_get(app, path))[button]
    return _send(app, action["send"], {**action["data"], **answers})


# --------------------------------------------------------------------------
# A candidate for each Premium member
# --------------------------------------------------------------------------


def _their_coach(*members):
    """The coach of ``members``, as ``coach_page`` wants them."""
    coach = _coach_for(members[0])
    for member in members:
        CrushProfile.objects.filter(user=member).update(assigned_coach=coach)
        PremiumMembership.objects.filter(user=member).update(coach=coach)
    _grant_consent(coach.user)
    return SimpleNamespace(coach=coach, coach_user=coach.user, app=_app(coach.user))


@pytest.fixture
def curating():
    """Premium members in every state, and a candidate who told everything."""
    prem, asked, happy, new = (
        _make_user(username=name, preferred_genders=["F"], onboarded=name != "new")
        for name in ("prem", "asked", "happy", "new")
    )
    team = _their_coach(prem, asked, happy, new)
    anna = _make_user(
        username="anna", gender="F", preferred_genders=["M"], premium=False
    )
    _set_gate_questions(anna)
    membership = anna.crush_connect_membership
    membership.relationship_goal = "open"
    membership.lifestyle_energy = "mix"
    membership.languages = ["en", "lu"]
    membership.height_cm = 170
    membership.smoking = "never"
    membership.wants_children = "yes"
    membership.save()
    CrushProfile.objects.filter(user=anna).update(
        bio="Loves the forest", interests="Hiking, Wine"
    )
    anna.crushprofile.sought_qualities.add(Trait.objects.first())
    propose_coach_pick(team.coach, asked, anna)
    pick = propose_coach_pick(team.coach, happy, anna)
    ConnectCoachPick.objects.filter(pk=pick.pk).update(status="accepted")
    team.prem, team.asked, team.new, team.anna = prem, asked, new, anna
    return team


def _curate(member):
    return f"{CURATION}member/{member.pk}/"


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_picks_say_what_the_page_says(curating, language):
    screen = coach_page(curating, CURATION, language)
    (block,) = _kind(screen, "rows")
    assert len(block["items"]) == 4


@pytest.mark.parametrize("language", LANGUAGES)
def test_nobody_to_pick_for(language):
    team = make_team()
    assert _kind(coach_page(team, CURATION, language), "notice")


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_candidate_says_what_the_page_says(curating, language):
    for member in (curating.prem, curating.asked):
        coach_page(curating, _curate(member), language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_candidates(curating, language):
    curating.anna.delete()
    screen = coach_page(curating, _curate(curating.prem), language)
    assert _kind(screen, "notice")


def test_picking_a_candidate(curating):
    path = _curate(curating.prem)
    answer = _answer(curating.app, path, "Pick as their match", {"note": "Both hike"})
    assert answer["message"] == "Pick proposed — Prem will see it on their next visit."
    pick = ConnectCoachPick.objects.get(member=curating.prem)
    assert (pick.candidate, pick.note) == (curating.anna, "Both hike")
    screen = _get(curating.app, path)
    assert not _kind(screen, "form")
    assert "Already proposed to this member" in _words(screen["blocks"])


def test_only_for_their_own_coach(curating):
    team = make_team()
    path = _curate(curating.prem).replace("/en/", "/api/app/v1/screens/")
    assert _app(team.coach_user).get(path).status_code == 404


# --------------------------------------------------------------------------
# Crush Sparks
# --------------------------------------------------------------------------


@pytest.fixture
def team():
    team = make_team()
    team.ana, team.ben, team.cleo = map(team._member, ("Ana", "Ben", "Cleo"))
    for profile in (team.ana, team.ben, team.cleo):
        EventRegistration.objects.get_or_create(
            event=team.event, user=profile.user, defaults={"status": "attended"}
        )
    EventRegistration.objects.update(status="attended")
    team.app = _app(team.coach_user)
    return team


def _spark(team, status="pending_review", recipient="ben", **more):
    return CrushSpark.objects.create(
        event=team.event,
        sender=team.ana.user,
        recipient=getattr(team, recipient).user if recipient else None,
        status=status,
        **more,
    )


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_sparks_say_what_the_page_says(team, language):
    _spark(team)
    _spark(team, "requested", None, sender_description="The one in the red dress")
    for state in CrushSpark.Status.values:
        _spark(team, state, "cleo")
    coach_page(team, SPARKS, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_sparks(team, language):
    screen = coach_page(team, SPARKS, language)
    assert _kind(screen, "notice")


def _review(spark):
    return f"{SPARKS}{spark.pk}/assign/"


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_review_says_what_the_page_says(team, language):
    spark = _spark(team, sender_description="We talked about boats")
    coach_page(team, _review(spark), language)


@pytest.mark.parametrize(
    "button, status, said",
    [
        (
            "Approve",
            "coach_approved",
            "Spark approved! The sender will be notified to create their journey.",
        ),
        ("Reject", "cancelled", "Spark rejected."),
    ],
)
def test_reviewing_a_spark(team, button, status, said):
    spark = _spark(team)
    answer = _answer(team.app, _review(spark), button, {"coach_notes": "Fine"})
    assert (answer["message"], answer["path"]) == (said, SPARKS)
    spark.refresh_from_db()
    assert (spark.status, spark.coach_notes) == (status, "Fine")
    assert spark.assigned_coach == team.coach


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("query", ["", "?q=Ben", "?q=nobody"])
def test_whom_a_sender_meant(team, language, query):
    spark = _spark(team, "requested", None, sender_description="The one in red")
    screen = coach_page(team, _review(spark) + query, language)
    assert bool(_kind(screen, "notice")) == (query == "?q=nobody")


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_sender_who_was_alone(team, language):
    spark = _spark(team, "requested", None)
    EventRegistration.objects.exclude(user=team.ana.user).delete()
    assert _kind(coach_page(team, _review(spark), language), "notice")


def test_saying_whom_a_sender_meant(team):
    spark = _spark(team, "requested", None)
    path = _review(spark) + "?q=Ben"
    (button,) = [
        action
        for block in _kind(_get(team.app, path), "rows")
        for item in block["items"]
        for action in item["actions"]
    ]
    answer = _send(team.app, button["send"], button["data"])
    assert answer["path"] == SPARKS
    spark.refresh_from_db()
    assert (spark.recipient, spark.status) == (team.ben.user, "coach_assigned")


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(curating, team):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    now = timezone.now()
    spark = _spark(team, sender_description="We talked about boats")
    old = _spark(team, "requested", None, sender_description="The one in red")
    CrushSpark.objects.update(created_at=now - timedelta(hours=3))
    _spark(team, "delivered", "cleo")
    paths = {
        "curation": (curating.app, CURATION),
        "candidates": (curating.app, _curate(curating.prem)),
        "sparkReviews": (team.app, SPARKS),
        "sparkReview": (team.app, _review(spark)),
        "sparkAssign": (team.app, _review(old)),
    }
    current = {
        name: {"path": path, "screen": _get(app, path)}
        for name, (app, path) in paths.items()
    }
    fixture = APP_FIXTURES / "coach_picks.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
