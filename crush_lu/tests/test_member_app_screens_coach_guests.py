"""Inviting guests and the Connect showcase in the member app
(``crush_lu/api_member_app_screens_coach_guests.py``)."""

import copy
import json
import os
from datetime import date

import pytest
from django.core import mail
from django.core.cache import cache
from django.template.response import TemplateResponse
from django.utils import timezone

from crush_lu.models import (
    CallAttempt,
    CrushProfile,
    EventInvitation,
    ProfileSubmission,
)
from crush_lu.tests.photo_storage_helpers import stub_photo_deletes
from crush_lu.tests.test_connect_showcase import _member as connect_member
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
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

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture(autouse=True)
def app_on(settings, monkeypatch):
    cache.clear()
    stub_photo_deletes(monkeypatch, lambda name: None)
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def team():
    team = make_team()
    team.app = _app(team.coach_user)
    return team


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def _titles(screen):
    return [panel["title"] for panel in _kind(screen, "panel")]


def _panel(screen, name):
    return next(
        panel for panel in _kind(screen, "panel") if panel["title"].startswith(name)
    )


# --------------------------------------------------------------------------
# Invitations by SMS
# --------------------------------------------------------------------------


@pytest.fixture
def sms(team):
    """An event for members who are not verified, with everyone it is for."""
    team = copy.copy(team)
    event = make_event(
        team,
        profile_requirement="unverified",
        min_age=20,
        max_age=60,
    )
    team.event = event
    team.people = {}
    for number, (name, gender) in enumerate(
        [("Ana", "F"), ("Ben", "M"), ("Cleo", ""), ("Dora", "F")]
    ):
        profile = team._profile(
            f"{name.lower()}@example.com",
            name=name,
            phone_verified=True,
            phone_number=f"+35269177700{number}",
            date_of_birth=date(1995, 5, 5),
        )
        profile.gender = gender
        profile.save()
        team.people[name] = profile
    team.asked = ProfileSubmission.objects.create(
        profile=team.people["Dora"], coach=team.coach, status="pending"
    )
    CallAttempt.objects.create(
        profile=team.people["Ben"],
        coach=team.coach,
        event=event,
        result="event_invite_sms",
    )
    waiting = book(team, event, "Eve", status="waitlist")
    waiting.user.crushprofile.phone_number = "+352691777009"
    waiting.user.crushprofile.phone_verified = True
    waiting.user.crushprofile.save()
    book(team, event, "Fay", status="cancelled")
    team.path = f"/en/coach/events/{event.pk}/sms-invite/"
    return team


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("query", ["", "?urgent=1", "?who=F"])
def test_the_words_of_the_sms_page(sms, query, language):
    coach_page(sms, sms.path + query, language)


def test_the_languages_of_the_event(sms, monkeypatch):
    # The page can't look for them in SQLite, so they are put in here.
    languages = {
        "has_language_filter": True,
        "event_languages_display": [{"flag": "🇫🇷", "name": "Français"}],
    }
    monkeypatch.setattr(
        "crush_lu.views_coach.TemplateResponse",
        lambda request, name, shown: TemplateResponse(
            request, name, {**shown, **languages}
        ),
    )
    assert "🇫🇷 Français" in _text(_get(sms.app, sms.path))


def test_whom_an_sms_is_for(sms):
    screen = _get(sms.app, sms.path)
    assert _titles(screen)[0] == "Dora ♀"
    assert sorted(_titles(screen)[1:]) == ["Ana ♀", "Ben ♂", "Cleo ⚪"]
    assert [*_buttons(_panel(screen, "Ana"))] == ["Open SMS", "Log Sent"]
    assert "Sent" in _text({"blocks": [_panel(screen, "Ben")]})
    assert [*_buttons(_panel(screen, "Ben"))] == []
    # The message opens in the phone's own app.
    [write, _log] = _kind(_panel(screen, "Ana"), "tools")[0]["actions"]
    assert write["path"].startswith("sms:+352691777000?body=")

    [women] = [tab for tab in _kind(screen, "tabs")[0]["items"] if "♀" in tab["title"]]
    assert women["title"] == "♀ Women (2)"
    assert _titles(_get(sms.app, women["path"])) == ["Dora ♀", "Ana ♀"]


def test_note_that_an_sms_was_sent(sms):
    screen = _get(sms.app, sms.path)
    for name in ("Ana", "Dora"):
        answer = _tap(sms.app, _panel(screen, name), "Log Sent")
        assert (answer["path"], answer["screen"]) == (None, None)
        screen = _get(sms.app, sms.path)
        assert [*_buttons(_panel(screen, name))] == []
    assert CallAttempt.objects.filter(submission=sms.asked).count() == 1
    assert CallAttempt.objects.filter(profile=sms.people["Ana"]).count() == 1


def test_a_seat_is_free_at_the_last_minute(sms):
    screen = _get(sms.app, sms.path)
    assert "Eve ♂" not in _titles(screen)
    answer = next(
        action
        for tools in _kind(screen, "tools")
        for action in tools["actions"]
        if "Last-Minute" in action["button"]
    )
    screen = _get(sms.app, answer["path"])
    assert _titles(screen)[0].startswith("Eve")
    # Somebody who was invited before may hear about it too.
    assert [*_buttons(_panel(screen, "Ben"))] == ["Open SMS 🚨"]
    women = next(
        tab for tab in _kind(screen, "tabs")[0]["items"] if "♀" in tab["title"]
    )
    assert "urgent=1" in women["path"]


def test_a_long_list_comes_in_parts(sms, monkeypatch):
    monkeypatch.setattr("crush_lu.api_member_app_screens_coach_guests.SMS_PER_PAGE", 2)
    first = _get(sms.app, sms.path)
    assert len(_titles(first)) == 2
    assert "Submitted Profiles 1" in _text(first)
    assert "Incomplete Profiles 3" in _text(first)
    second = _get(sms.app, sms.path + "?page=2")
    assert len(_titles(second)) == 2
    assert "Submitted Profiles 1" not in _text(second)
    assert "Page 2 of 2" in _text(second)
    assert len({*_titles(first), *_titles(second)}) == 4


def test_nobody_to_write_to(sms):
    CrushProfile.objects.update(phone_verified=False)
    screen = coach_page(sms, sms.path)
    assert _titles(screen) == []


# --------------------------------------------------------------------------
# Invitations to a private event
# --------------------------------------------------------------------------


@pytest.fixture
def private(team):
    team = copy.copy(team)
    event = make_event(team, title="Tasting", is_private_invitation=True)
    event.coaches.add(team.coach)
    now = timezone.now()

    def invite(name, **fields):
        return EventInvitation.objects.create(
            event=event,
            guest_email=f"{name.lower()}@example.org",
            guest_first_name=name,
            guest_last_name="Weber",
            invited_by=team.coach_user,
            **fields,
        )

    team.asks = invite("Ana", status="accepted", accepted_at=now)
    team.waits = invite("Ben")
    team.comes = invite(
        "Carl",
        status="accepted",
        approval_status="approved",
        approved_at=now,
        created_user=team._member("Carl").user,
    )
    invite("Dan", approval_status="rejected", approval_notes="Too late")
    team.event = event
    team.path = f"/en/coach/event/{event.pk}/invitations/"
    return team


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_words_of_the_invitations(private, language):
    sure = {
        "en": "Are you sure you want to reject Ana Weber?",
        "de": "Möchtest du Ana Weber wirklich ablehnen?",
        "fr": "Êtes-vous sûr(e) de vouloir refuser Ana Weber ?",
    }
    # The page writes the name in bold.
    coach_page(private, private.path, language, but=[sure[language]])


def test_nobody_is_invited_yet(private):
    EventInvitation.objects.all().delete()
    assert "No Invitations Yet" in _text(coach_page(private, private.path))


def test_only_the_coaches_of_the_event_invite(private):
    private.event.coaches.clear()
    answer = _get(private.app, private.path)
    assert answer == {
        "path": "/en/coach/dashboard/",
        "message": "You are not assigned to manage this event.",
    }


def test_send_an_invitation(private):
    screen = _get(private.app, private.path)
    [form, _reject] = _kind(screen, "form")
    guest = {"first_name": "Eve", "last_name": "Muller", "email": "eve@example.org"}
    answer = _post(
        private.app,
        form["submit"]["send"],
        {**form["submit"]["data"], **guest},
    ).json()
    assert "eve@example.org" in answer["message"]
    assert "Eve Muller" in _titles(answer["screen"])
    assert EventInvitation.objects.filter(guest_email="eve@example.org").exists()
    assert mail.outbox[0].to == ["eve@example.org"]

    again = _post(
        private.app,
        form["submit"]["send"],
        {**form["submit"]["data"], **guest},
    ).json()
    assert "already exists" in again["message"]


def test_decide_who_comes(private):
    screen = _get(private.app, private.path)
    answer = _tap(private.app, _panel(screen, "Ana"), "Approve")
    assert "Ana Weber approved" in answer["message"]
    private.asks.refresh_from_db()
    assert private.asks.approval_status == "approved"

    private.asks.approval_status = "pending_approval"
    private.asks.save()
    [form] = _kind(_panel(screen, "Ana"), "form")
    sent = {**form["submit"]["data"], "rejection_notes": "No seat"}
    answer = _post(private.app, form["submit"]["send"], sent).json()
    assert "rejected" in answer["message"]
    private.asks.refresh_from_db()
    assert private.asks.approval_notes == "No seat"


def test_give_the_link_to_a_guest(private):
    screen = _get(private.app, private.path)
    link = _buttons(_panel(screen, "Ben"))["Copy Link"]["copy"]
    assert link.endswith(f"/en/invite/{private.waits.invitation_code}/")


# --------------------------------------------------------------------------
# Connect showcase
# --------------------------------------------------------------------------


@pytest.fixture
def showcase(team, monkeypatch):
    # The deck is shuffled; here Lena always comes first.
    monkeypatch.setattr(
        "random.sample",
        lambda pool, size: sorted(pool, key=lambda user: user.pk)[:size],
    )
    team = copy.copy(team)
    team.event = make_event(team, title="Mixer")
    team.path = f"/en/coach/events/{team.event.pk}/connect-showcase/"
    lena = connect_member("lena", languages=["en", "fr"])
    membership = lena.crush_connect_membership
    membership.relationship_goal = "serious"
    membership.lifestyle_energy = (
        type(membership)._meta.get_field("lifestyle_energy").choices[0][0]
    )
    membership.save()
    mara = connect_member("mara", preferred_genders=["F"])
    mara.crushprofile.event_languages = ["lu"]
    mara.crushprofile.save()
    team.lena, team.mara = lena, mara
    return team


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_words_of_the_filters(showcase, language):
    coach_page(showcase, showcase.path, language, but=["Age", "Alter", "Âge"])


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_words_of_the_cards(showcase, language):
    coach_page(showcase, showcase.path + "?show=1", language)


def _filter(showcase, **answers):
    [form] = _kind(_get(showcase.app, showcase.path), "form")
    answer = _post(
        showcase.app,
        form["submit"]["send"],
        {**form["submit"]["data"], "age": [18, 99], **answers},
    ).json()
    return answer["path"]


def test_choose_whom_to_show(showcase):
    path = _filter(showcase, genders=["F"], guest_gender="M", guest_age="30")
    assert "age_min=18&age_max=99" in path
    screen = _get(showcase.app, path)
    [deck] = _kind(screen, "deck")
    assert [card["member"]["id"] for card in deck["cards"]] == [showcase.lena.pk]
    assert "1 member matches" in _text(screen)
    [shuffle, change] = deck["actions"]
    assert _get(showcase.app, shuffle["path"])["title"] == screen["title"]
    # The answers are still there.
    [form] = _kind(_get(showcase.app, change["path"]), "form")
    [first, guest] = form["sections"]
    assert first["fields"][0]["value"] == ["F"]
    assert [field["value"] for field in guest["fields"]] == ["M", "30"]


def test_nobody_fits(showcase):
    screen = coach_page(showcase, _filter(showcase, genders=["M"]))
    assert "No Crush Connect member matches these filters." in _text(screen)


def test_a_guest_sees_only_photos_that_a_coach_approved(showcase):
    [deck] = _kind(_get(showcase.app, showcase.path + "?show=1"), "deck")
    photos = [photo for card in deck["cards"] for photo in card["member"]["photos"]]
    assert photos
    assert all(photo["url"].endswith("?view=public") for photo in photos)


def test_the_languages_of_the_event_profile_stand_in(showcase):
    [deck] = _kind(_get(showcase.app, showcase.path + "?show=1"), "deck")
    languages = {
        card["member"]["id"]: card["member"]["languages"] for card in deck["cards"]
    }
    assert languages[showcase.lena.pk] == ["English", "Français"]
    assert languages[showcase.mara.pk] == ["LU"]


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(sms, private, showcase):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    paths = {
        "smsInvites": sms.path,
        "smsUrgent": sms.path + "?urgent=1",
        "invitations": private.path,
        "showcaseFilters": showcase.path,
        "showcase": showcase.path + "?show=1",
    }
    current = {
        name: {"path": path, "screen": _get(sms.app, path)}
        for name, path in paths.items()
    }
    fixture = APP_FIXTURES / "coach_guests.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
