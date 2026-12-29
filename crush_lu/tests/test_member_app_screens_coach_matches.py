"""The matches and introductions of the coaches in the member app
(``crush_lu/api_member_app_screens_coach_matches.py``)."""

import json
import os
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    ConnectionMessage,
    CrushConnectMembership,
    CrushProfile,
    EventConnection,
    MatchScore,
    ProfileSubmission,
    Trait,
)
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _buttons,
    _get,
    _kind,
    _post,
    _send,
    _tap,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

MATCHES = "/en/coach/connections/"
PAIRS = "/en/coach/match-pairs/"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


def _somebody(team, name, gender):
    profile = team._member(name)
    CrushProfile.objects.filter(pk=profile.pk).update(gender=gender, is_approved=True)
    profile.refresh_from_db()
    return profile


@pytest.fixture
def team():
    team = make_team()
    team.ana = _somebody(team, "Ana", "F")
    team.ben = _somebody(team, "Ben", "M")
    team.app = _app(team.coach_user)
    return team


def _pair(team, one=None, other=None, **fields):
    one, other = one or team.ana, other or team.ben
    return EventConnection.objects.create(
        event=team.event, requester=one.user, recipient=other.user, **fields
    )


def _match(team, *who, **fields):
    fields = {"flow": EventConnection.FLOW_SWIPE, "status": "shared", **fields}
    fields.setdefault("shared_at", timezone.now() - timedelta(days=2))
    return _pair(team, *who, **fields)


def _text(screen):
    return " ".join(_words(screen["blocks"]))


# --------------------------------------------------------------------------
# After an event
# --------------------------------------------------------------------------


@pytest.fixture
def matched(team):
    """A pair that writes, and one that does not."""
    first = _match(team)
    ConnectionMessage.objects.create(
        connection=first, sender=team.ana.user, message="A secret between us"
    )
    ProfileSubmission.objects.create(
        profile=team.ana,
        coach=team.coach,
        status="approved",
        reviewed_at=timezone.now(),
    )
    _match(team, _somebody(team, "Cleo", "F"), _somebody(team, "Dan", "M"))
    return team


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("filtered", ["", "?chat=silent", "?q=nobody", "?event={}"])
def test_the_matches_say_what_the_page_says(matched, language, filtered):
    path = MATCHES + filtered.format(matched.event.pk)
    coach_page(matched, path, language, signs="♀|♂")


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_matches_yet(team, language):
    screen = coach_page(team, MATCHES, language)
    assert not _kind(screen, "people")


def test_looking_for_a_match(matched):
    screen = _get(matched.app, MATCHES)
    assert "A secret between us" not in _text(screen)
    [asked] = _kind(screen, "form")
    data = {**asked["submit"]["data"], "q": "cleo", "event": str(matched.event.pk)}
    path = _send(matched.app, asked["submit"]["send"], data)["path"]
    found = _get(matched.app, path)
    [people] = _kind(found, "people")
    assert [item["member"]["name"] for item in people["items"]] == ["Cleo ♀", "Dan ♂"]
    [chats] = _kind(found, "tabs")
    [silent] = [item for item in chats["items"] if item["title"] == "No messages yet"]
    assert "q=cleo" in silent["path"]


def test_the_old_addresses(team):
    for path in ("/en/coach/connections/queue/", "/en/coach/event-matches/"):
        answer = _get(team.app, f"{path}?event={team.event.pk}")
        assert answer["path"] == f"{MATCHES}?event={team.event.pk}"


# --------------------------------------------------------------------------
# An introduction
# --------------------------------------------------------------------------


def _review(pair):
    return f"{MATCHES}{pair.pk}/"


INTRODUCTIONS = {
    "unassigned": {"status": "accepted"},
    "assigned": {"status": "accepted", "assigned_coach": True},
    "reviewing": {
        "status": "coach_reviewing",
        "assigned_coach": True,
        "requester_note": "We both like hiking",
        "requester_consents_to_share": True,
    },
    "approved": {
        "status": "coach_approved",
        "assigned_coach": True,
        "coach_introduction": "Two hikers",
        "coach_approved_at": True,
        "responded_at": True,
    },
    "done": {"status": "shared", "shared_at": True},
}
LEADS = {
    "free": {},
    "mine": {"assigned_coach": True},
    "planned": {
        "assigned_coach": True,
        "status": "coach_reviewing",
        "coach_call_scheduled_at": True,
        "requester_consents_to_share": True,
    },
    "called": {
        "assigned_coach": True,
        "status": "coach_approved",
        "coach_call_completed_at": True,
        "requester_consents_to_share": True,
        "recipient_consents_to_share": True,
        "recipient_response": "consented",
    },
    "over": {"assigned_coach": True, "status": "declined"},
}


def _fields(team, fields):
    fields = {
        name: timezone.now() if value is True and name.endswith("_at") else value
        for name, value in fields.items()
    }
    if fields.get("assigned_coach"):
        fields["assigned_coach"] = team.coach
    return fields


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", INTRODUCTIONS)
def test_an_introduction_says_what_the_page_says(team, state, language):
    pair = _pair(team, **_fields(team, INTRODUCTIONS[state]))
    ConnectionMessage.objects.create(
        connection=pair, sender=team.coach_user, message="Hello", is_coach_message=True
    )
    coach_page(team, _review(pair), language, signs="♀|♂")


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", LEADS)
def test_a_crush_says_what_the_page_says(team, state, language):
    crush = {"flow": EventConnection.FLOW_CRUSH, "requester_note": "Those eyes"}
    lead = _pair(team, **crush, **_fields(team, LEADS[state]))
    coach_page(team, _review(lead), language, signs="♀|♂")


def test_introducing_two_members(team):
    pair = _pair(team, status="accepted")
    path = _review(pair)
    assert _tap(team.app, _get(team.app, path), "Claim Connection")["message"]
    _tap(team.app, _get(team.app, path), "Start Review")
    screen = _get(team.app, path)
    asked = _kind(screen, "form")[0]
    _notes, words = asked["sections"][0]["fields"]
    # Ready texts, to change before they are sent.
    assert words["options"]
    approve = asked["actions"][0]
    assert approve["question"]["yes"] == "Confirm"
    data = {**approve["data"], "coach_notes": "Shy", "coach_introduction": "Say hi"}
    answer = _send(team.app, approve["send"], data)
    assert answer["message"].startswith("Connection approved!")
    pair.refresh_from_db()
    assert (pair.status, pair.coach_introduction) == ("coach_approved", "Say hi")

    asked = _kind(_get(team.app, path), "form")[-1]
    data = {**asked["submit"]["data"], "message": "How about coffee?"}
    _send(team.app, asked["submit"]["send"], data)
    assert "How about coffee?" in _text(_get(team.app, path))


def test_working_on_a_crush(team):
    lead = _pair(team, flow=EventConnection.FLOW_CRUSH, requester_note="Those eyes")
    path = _review(lead)
    screen = _get(team.app, path)
    assert "Those eyes" not in json.dumps(screen)
    _tap(team.app, screen, "Claim this lead")
    screen = _get(team.app, path)
    assert "Those eyes" in _text(screen)
    _tap(team.app, screen, "Start review")
    plan, outcome, *_rest = _kind(_get(team.app, path), "form")
    call = {**plan["submit"]["data"], "scheduled_at": "2027-01-05T18:30"}
    _send(team.app, plan["submit"]["send"], call)
    _send(
        team.app,
        outcome["submit"]["send"],
        {**outcome["submit"]["data"], "call_outcome": "completed"},
    )
    lead.refresh_from_db()
    assert lead.coach_call_scheduled_at and lead.coach_call_completed_at
    _tap(team.app, _get(team.app, path), "They consented on the call")
    _tap(team.app, _get(team.app, path), "They said yes")
    screen = _get(team.app, path)
    assert "Make the introduction" not in _buttons(screen)
    EventConnection.objects.filter(pk=lead.pk).update(status="coach_approved")
    _tap(team.app, _get(team.app, path), "Make the introduction")
    lead.refresh_from_db()
    assert lead.status == "shared"


def test_the_matches_of_swiping_stay_private(team):
    assert _post(team.app, _review(_match(team))).status_code == 404


# --------------------------------------------------------------------------
# The other half of a crush
# --------------------------------------------------------------------------


OUTREACH = {
    "new": {},
    "asked": {"recipient_outreach_at": True},
    "yes": {"recipient_response": "consented", "recipient_response_at": True},
    "no": {"recipient_response": "declined", "recipient_response_at": True},
    "over": {"status": "declined"},
}


def _task(team, **fields):
    lead = _pair(
        team,
        flow=EventConnection.FLOW_CRUSH,
        requester_note="Those eyes",
        assigned_coach=team.other_coach,
        recipient_coach=team.coach,
        **_fields(team, fields),
    )
    return lead, f"/en/coach/crush-outreach/{lead.pk}/"


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", OUTREACH)
def test_the_outreach_says_what_the_page_says(team, state, language):
    _lead, path = _task(team, **OUTREACH[state])
    # The page has the way to the member on their name.
    but = {"en": "View Profile", "de": "Profil ansehen", "fr": "Voir le profil"}
    screen = coach_page(team, path, language, but=[but[language]])
    assert "Ana" not in json.dumps(screen)
    assert "Those eyes" not in json.dumps(screen)


def test_asking_the_member(team):
    lead, path = _task(team)
    _tap(team.app, _get(team.app, path), "Mark done")
    _tap(team.app, _get(team.app, path), "They said yes")
    lead.refresh_from_db()
    assert lead.recipient_outreach_at
    assert lead.recipient_response == "consented"


# --------------------------------------------------------------------------
# What the scores say
# --------------------------------------------------------------------------


@pytest.fixture
def scored(team):
    membership = CrushConnectMembership.objects.create(user=team.ana.user)
    membership.sought_qualities.add(Trait.objects.first())
    ProfileSubmission.objects.create(
        profile=team.ana,
        coach=team.coach,
        status="approved",
        reviewed_at=timezone.now(),
    )
    MatchScore.objects.create(
        user_a=team.ana.user, user_b=team.ben.user, score_final=0.91, score_language=0.5
    )
    return team


def _scores_of(profile):
    return f"/en/coach/member/{profile.user_id}/matches/"


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_scores_say_what_the_pages_say(scored, language):
    for path in (PAIRS, _scores_of(scored.ana), _scores_of(scored.ben)):
        coach_page(scored, path, language, signs="♀|♂|♦ ")


@pytest.mark.parametrize("language", LANGUAGES)
def test_nothing_to_score(team, language):
    membership = CrushConnectMembership.objects.create(user=team.ana.user)
    membership.sought_qualities.add(Trait.objects.first())
    for path in (PAIRS, _scores_of(team.ana)):
        coach_page(team, path, language, signs="♀|♂")


def test_a_match_opens_the_member(scored):
    first, second = _kind(_get(scored.app, _scores_of(scored.ana)), "people")
    assert first["items"][0]["member"]["name"] == "Ana ♀"
    assert second["items"][0]["path"] == f"/en/coach/member/{scored.ben.user_id}/"


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(matched):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    paths = {"matches": MATCHES}
    pair = _pair(
        matched,
        matched.ana,
        _somebody(matched, "Eli", "M"),
        **_fields(matched, INTRODUCTIONS["reviewing"]),
    )
    paths["introduction"] = _review(pair)
    lead = _pair(
        matched,
        matched.ben,
        _somebody(matched, "Fay", "F"),
        flow=EventConnection.FLOW_CRUSH,
        requester_note="Those eyes",
        **_fields(matched, LEADS["mine"]),
    )
    paths["crushLead"] = _review(lead)
    MatchScore.objects.create(
        user_a=matched.ana.user, user_b=matched.ben.user, score_final=0.91
    )
    paths["matchPairs"] = PAIRS
    current = {
        name: {"path": path, "screen": _get(matched.app, path)}
        for name, path in paths.items()
    }
    fixture = APP_FIXTURES / "coach_matches.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
