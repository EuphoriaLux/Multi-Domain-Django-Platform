"""The solo GPS route is a private exercise, separate from registered events."""

import pytest
from django.urls import reverse

from crush_lu.services.cache_christmas import MARKETS
from crush_lu.tests.test_cache_rehearsal import _make_coach, _make_user
from crush_lu.tests.test_cache_simulation import _event_state

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def field_url(settings, monkeypatch):
    settings.CRUSH_CACHE_ENABLED = True
    settings.DEBUG = False
    monkeypatch.setenv("DJANGO_ENV", "staging")
    return reverse("crush_lu:cache_rehearsal_solo")


def test_solo_shows_four_checkpoints_without_event_or_location_writes(
    client, field_url, mailoutbox
):
    client.force_login(_make_coach("solo-host"))
    assert field_url == "/en/coach/cache-rehearsal/solo/"
    mailbox = len(mailoutbox)
    before = _event_state()
    response = client.get(field_url)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert b"data-position-url=" not in response.content
    assert b"cache-simulation-live.js" not in response.content
    simulation = response.context["simulation"]
    assert len(simulation["rounds"]) == 7
    assert simulation["targets"] == [
        {"lat": float(lat), "lng": float(lng), "radius": radius}
        for _, _, lat, lng, radius, _ in MARKETS
    ]
    assert client.post(field_url).status_code == 405
    assert _event_state() == before
    assert len(mailoutbox) == mailbox


@pytest.mark.parametrize("reason", ["production", "disabled"])
def test_solo_hidden_outside_staging(client, field_url, monkeypatch, settings, reason):
    if reason == "production":
        monkeypatch.setenv("DJANGO_ENV", "production")
    else:
        settings.CRUSH_CACHE_ENABLED = False
    assert client.get(field_url).status_code == 404
    client.force_login(_make_coach("hidden-solo"))
    assert client.get(field_url).status_code == 404


def test_solo_requires_active_coach(client, field_url):
    assert client.get(field_url).status_code == 302
    client.force_login(_make_user("solo-member"))
    assert client.get(field_url).status_code == 302
    coach = _make_coach("solo-inactive")
    coach.crushcoach.is_active = False
    coach.crushcoach.save(update_fields=["is_active"])
    client.force_login(coach)
    assert client.get(field_url).status_code == 302
