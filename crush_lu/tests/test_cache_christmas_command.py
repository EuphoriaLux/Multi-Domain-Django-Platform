"""Coach setup, CLI setup and rerun guarantees for the Christmas market walk."""

import re

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from django.utils.translation import override

from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import CacheChallenge, CacheHunt, CacheTeamMember
from crush_lu.services.cache_christmas import round_content, station_hint
from crush_lu.tests.test_crush_cache import _grant_consent


@pytest.fixture
def market_event(sample_event, coach_user):
    _, coach = coach_user
    sample_event.event_type = "crush_cache"
    sample_event.is_published = False
    sample_event.max_participants = 8
    sample_event.save()
    sample_event.coaches.add(coach)
    return sample_event, coach


def _setup(event, coach):
    call_command("setup_cache_christmas", event_id=event.pk, coach_id=coach.pk)


def test_draft_has_four_stations_seven_rounds_and_no_players(
    market_event, django_user_model
):
    event, coach = market_event
    before = django_user_model.objects.count()
    with override("de"):
        _setup(event, coach)
    event.refresh_from_db()
    assert not event.is_published
    assert django_user_model.objects.count() == before
    assert not EventRegistration.objects.filter(event=event).exists()
    hunt = CacheHunt.objects.get(event=event)
    assert hunt.status == "draft" and hunt.started_at is None
    assert hunt.created_by_id == coach.user_id
    assert hunt.rotation_mode and hunt.navigation_mode == "compass"
    assert hunt.team_size_max == 4 and not hunt.allow_self_join
    assert list(hunt.teams.order_by("pk").values_list("name", flat=True)) == [
        "Sapin",
        "Étoile",
    ]
    assert not CacheTeamMember.objects.filter(hunt=hunt).exists()
    stations = list(hunt.ordered_stations().prefetch_related("challenges"))
    assert [s.order for s in stations] == [1, 2, 3, 4]
    assert [s.radius_meters for s in stations] == [100, 100, 100, 100]
    assert [len(s.challenges.all()) for s in stations] == [2, 2, 2, 1]
    assert all(s.unlock_mode == "gps" and s.latitude and s.longitude for s in stations)
    challenges = [c for s in stations for c in s.challenges.all()]
    assert [c.challenge_order for c in challenges] == [1, 2, 1, 2, 1, 2, 1]
    assert all(
        c.challenge_type == "open_text"
        and c.accepts_any_answer
        and c.points_awarded == 0
        for c in challenges
    )

    for language, first_title in [
        ("en", "Two truths and a lie"),
        ("fr", "Deux vérités et un mensonge"),
        ("de", "Zwei Wahrheiten und eine Lüge"),
    ]:
        with override(language):
            assert getattr(hunt, f"title_{language}")
            assert getattr(hunt, f"description_{language}")
            assert round_content(1)["title"] == first_title
            for station in stations:
                assert getattr(station, f"intro_text_{language}") == station_hint(
                    station.order
                )
            for number, challenge in enumerate(challenges, 1):
                content = round_content(number)
                assert content["title"] in getattr(challenge, f"question_{language}")
                assert content["instructions"] in getattr(
                    challenge, f"question_{language}"
                )
                assert len(content["cards"]) == (5 if number == 3 else 3)
                assert all(content["cards"])


def test_rerun_preserves_field_adjustments_and_teams(market_event):
    event, coach = market_event
    _setup(event, coach)
    hunt = CacheHunt.objects.get(event=event)
    teams = list(hunt.teams.order_by("pk").values_list("pk", "join_code"))
    station = hunt.stations.get(order=1)
    station.radius_meters = 19
    station.save(update_fields=["radius_meters"])
    _setup(event, coach)
    station.refresh_from_db()
    assert station.radius_meters == 19
    assert hunt.stations.count() == 4
    assert CacheChallenge.objects.filter(station__hunt=hunt).count() == 7
    assert list(hunt.teams.order_by("pk").values_list("pk", "join_code")) == teams


def test_preserves_an_existing_hunt(market_event):
    event, coach = market_event
    original = CacheHunt.objects.create(
        event=event, created_by=coach.user, title="Custom"
    )
    with pytest.raises(CommandError, match="already has a hunt"):
        _setup(event, coach)
    original.refresh_from_db()
    assert not original.rotation_mode
    assert not original.stations.exists()
    assert not original.teams.exists()


@pytest.mark.parametrize(
    "reason", ["wrong_type", "wrong_size", "cancelled", "unassigned", "inactive"]
)
def test_rejects_unsuitable_event_or_coach(market_event, reason):
    event, coach = market_event
    if reason == "wrong_type":
        MeetupEvent.objects.filter(pk=event.pk).update(event_type="speed_dating")
    elif reason == "wrong_size":
        MeetupEvent.objects.filter(pk=event.pk).update(max_participants=9)
    elif reason == "cancelled":
        MeetupEvent.objects.filter(pk=event.pk).update(is_cancelled=True)
    elif reason == "unassigned":
        event.coaches.remove(coach)
    else:
        coach.is_active = False
        coach.save(update_fields=["is_active"])
    with pytest.raises(CommandError):
        _setup(event, coach)
    assert not CacheHunt.objects.filter(event=event).exists()


def test_transaction_rolls_back_if_a_station_fails(market_event, monkeypatch):
    event, coach = market_event

    def fail_hint(number):
        if number == 3:
            raise RuntimeError("Missing directions")
        return "Test directions"

    monkeypatch.setattr("crush_lu.services.cache_christmas.station_hint", fail_hint)
    with pytest.raises(RuntimeError, match="Missing directions"):
        _setup(event, coach)
    assert not CacheHunt.objects.filter(event=event).exists()


@pytest.fixture
def coach_browser(market_event, settings):
    cache.clear()
    settings.ROOT_URLCONF = "azureproject.urls_crush"
    settings.CRUSH_CACHE_ENABLED = True
    settings.IOS_NATIVE_CACHE_ENABLED = False
    event, coach = market_event
    _grant_consent(coach.user)
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(coach.user)
    detail = f"/en/coach/events/{event.pk}/"
    return browser, detail, detail + "cache/christmas/"


def _form_token(response, url):
    form = (
        response.content.decode().split(f'action="{url}"', 1)[1].split("</form>", 1)[0]
    )
    return re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', form)[1]


def test_coach_can_set_up_from_event_page_once(coach_browser, market_event):
    browser, detail, setup = coach_browser
    event, coach = market_event
    response = browser.get(detail)
    assert response.status_code == 200
    assert b"Set up the Christmas market walk" in response.content
    token = _form_token(response, setup)
    assert browser.get(setup).status_code == 405
    assert browser.post(setup).status_code == 403
    assert not CacheHunt.objects.filter(event=event).exists()

    dashboard = f"/en/events/{event.pk}/cache/coach/"
    for _ in range(2):
        response = browser.post(setup, {"csrfmiddlewaretoken": token})
        assert response.status_code == 302 and response.url == dashboard
    event.refresh_from_db()
    assert not event.is_published
    hunt = event.cache_hunt
    assert hunt.created_by_id == coach.user_id
    assert hunt.status == "draft" and hunt.rotation_mode
    assert hunt.stations.count() == 4 and hunt.teams.count() == 2
    assert not hunt.memberships.exists()
    response = browser.get(detail)
    assert setup.encode() not in response.content
    assert dashboard.encode() in response.content


@pytest.mark.parametrize(
    "reason",
    [
        "disabled",
        "ios",
        "wrong_type",
        "wrong_size",
        "cancelled",
        "unassigned",
        "inactive",
    ],
)
def test_coach_cannot_submit_stale_setup_form(
    coach_browser, market_event, settings, reason
):
    browser, detail, setup = coach_browser
    event, coach = market_event
    token = _form_token(browser.get(detail), setup)
    headers = {}
    if reason == "disabled":
        settings.CRUSH_CACHE_ENABLED = False
    elif reason == "ios":
        headers["HTTP_X_CRUSH_CLIENT"] = "ios-app"
    elif reason == "wrong_type":
        MeetupEvent.objects.filter(pk=event.pk).update(event_type="speed_dating")
    elif reason == "wrong_size":
        MeetupEvent.objects.filter(pk=event.pk).update(max_participants=7)
    elif reason == "cancelled":
        MeetupEvent.objects.filter(pk=event.pk).update(is_cancelled=True)
    elif reason == "unassigned":
        event.coaches.remove(coach)
    else:
        coach.is_active = False
        coach.save(update_fields=["is_active"])

    response = browser.get(detail, **headers)
    assert response.status_code == (302 if reason == "inactive" else 200)
    assert setup.encode() not in response.content
    response = browser.post(setup, {"csrfmiddlewaretoken": token}, **headers)
    assert response.status_code == (302 if reason == "inactive" else 404)
    assert not CacheHunt.objects.filter(event=event).exists()


def test_setup_form_preserves_hunt_created_by_another_path(coach_browser, market_event):
    browser, detail, setup = coach_browser
    event, coach = market_event
    token = _form_token(browser.get(detail), setup)
    original = CacheHunt.objects.create(
        event=event, created_by=coach.user, title="Custom"
    )
    response = browser.post(setup, {"csrfmiddlewaretoken": token})
    assert response.status_code == 302
    assert response.url == f"/en/events/{event.pk}/cache/coach/"
    original.refresh_from_db()
    assert not original.rotation_mode
    assert not original.stations.exists() and not original.teams.exists()
