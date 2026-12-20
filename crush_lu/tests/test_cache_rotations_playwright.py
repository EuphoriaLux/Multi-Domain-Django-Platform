"""Eight independent phones sharing one Christmas walk and a server clock.

Run with pytest -m playwright -n 0 crush_lu/tests/test_cache_rotations_playwright.py
Add --browser chromium --browser-channel msedge to use a local Edge installation.
"""

from contextlib import nullcontext
from datetime import timedelta
from threading import Lock

import pytest
from django.core.cache import cache
from django.core.handlers.wsgi import WSGIHandler
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from playwright.sync_api import expect

from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import CacheStationAttempt, CacheTeamMember
from crush_lu.services import cache_rotations
from crush_lu.tests.test_cache_rehearsal import _make_coach, _make_user
from crush_lu.tests.test_connect_chat_block_confirm_playwright import _log_in

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db(transaction=True),
    pytest.mark.urls("azureproject.urls_crush"),
    pytest.mark.browser_context_args(
        viewport={"width": 390, "height": 844}, has_touch=True, service_workers="block"
    ),
]

# Independent of the scheduling code. Each line is one round, in station order.
PAIRS = (
    ("AB", "CD", "EF", "GH"),
    ("AC", "BD", "EG", "FH"),
    ("AD", "BC", "EH", "FG"),
    ("AE", "BF", "CG", "DH"),
    ("AF", "BG", "CH", "DE"),
    ("AG", "BH", "CE", "DF"),
    ("AH", "BE", "CF", "DG"),
)


@pytest.fixture
def db_guard(monkeypatch):
    # pytest-django shares ONE in-memory SQLite connection across all HTTP
    # threads and the test. Avoid overlapping transactions on that connection.
    # File-backed SQLite and PostgreSQL exercise normal concurrent requests.
    if connection.vendor != "sqlite" or not connection.is_in_memory_db():
        return nullcontext()
    guard = Lock()
    handle = WSGIHandler.__call__

    def serialized(handler, environ, start_response):
        with guard:
            return handle(handler, environ, start_response)

    monkeypatch.setattr(WSGIHandler, "__call__", serialized)
    return guard


@pytest.fixture
def walk(client, settings):
    cache.clear()
    settings.CRUSH_CACHE_ENABLED = True
    coach = _make_coach("market-coach")
    event = MeetupEvent.objects.create(
        title="Four markets",
        description="Seven conversations",
        event_type="crush_cache",
        date_time=timezone.now(),
        registration_deadline=timezone.now() - timedelta(hours=1),
        location="Luxembourg",
        address="Place de Paris",
        max_participants=8,
        is_published=True,
    )
    event.coaches.add(coach.crushcoach)
    call_command(
        "setup_cache_christmas", event_id=event.pk, coach_id=coach.crushcoach.pk
    )
    hunt = event.cache_hunt
    teams = list(hunt.teams.order_by("pk"))
    players = {}
    for team, seats in zip(teams, ("ABCD", "EFGH"), strict=True):
        for seat in seats:
            user = _make_user(f"market-{seat}")
            players[seat] = user
            user.first_name = f"Player {seat}"
            user.save(update_fields=["first_name"])
            registration = EventRegistration.objects.create(
                event=event, user=user, status="attended"
            )
            CacheTeamMember.objects.create(
                hunt=hunt, team=team, registration=registration
            )

    client.force_login(coach)
    response = client.post(f"/en/events/{event.pk}/cache/coach/start/")
    assert response.status_code == 302
    hunt.refresh_from_db()
    assert hunt.is_live and hunt.started_at
    return hunt, teams, players


def _arrive(team, station, when, db_guard):
    # Simulate the GPS fix only. Let the server coordinate both teams and
    # advance the stations through the same HTTP requests as a real phone.
    with db_guard:
        CacheStationAttempt.objects.update_or_create(
            team=team, station=station, defaults={"arrived_at": when}
        )


def _sync(page, phase):
    # Exercise the normal reconnect handler instead of sleeping between polls.
    page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(page.locator("#cache-rotations")).to_have_attribute(
        "data-phase", phase, timeout=12_000
    )


def _check_round(phones, number, seconds_left):
    for seat, page in phones.items():
        if number == 4 and seat == "H":
            # The other seven have already switched to cross-team pairs.
            page.context.set_offline(False)
            page.reload()
        _sync(page, "round")
        panel = page.locator("#cache-rotations")
        expect(panel).to_have_attribute("data-round", str(number))
        expect(panel).to_have_attribute("data-seat", seat)
        timer = page.locator("#rotation-timer")
        expect(timer).to_be_visible()
        minutes, seconds = map(int, timer.inner_text().split(":"))
        # Allow for transit and rendering, but a reload must not reset the clock.
        assert seconds_left - 10 <= minutes * 60 + seconds <= seconds_left
    for a, b in PAIRS[number - 1]:
        for own, partner in ((a, b), (b, a)):
            letter = phones[own].locator("#rotation-partner-seat")
            expect(letter).to_be_visible()
            expect(letter).to_have_text(partner)
            name = phones[own].locator("#rotation-partner-name")
            expect(name).to_have_text(f"Player {partner}")


def test_eight_phones_share_all_seven_rounds(
    walk, live_server, monkeypatch, db_guard, new_context, is_firefox
):
    hunt, (first, second), players = walk
    # Only the rotation calculation sees this clock. Sessions, CSRF, the
    # live server and the real JS polling loop retain their normal clocks.
    now = hunt.started_at
    monkeypatch.setattr(cache_rotations, "now", lambda: now)
    stations = list(hunt.ordered_stations())
    phones = {}
    for seat, user in players.items():
        context = new_context(is_mobile=not is_firefox)
        context.route("https://**", lambda route: route.abort())
        page = context.new_page()
        _log_in(page, live_server.url, user)
        phones[seat] = page
    for seat, page in phones.items():
        lang = "fr" if seat in "ACEG" else "en"
        url = f"{live_server.url}/{lang}/events/{hunt.event_id}/cache/play/"
        assert page.goto(url).status == 200
        assert page.url == url

    rounds = ((1, 2), (3, 4), (5, 6), (7,))
    for station, numbers in zip(stations, rounds, strict=True):
        for page in phones.values():
            _sync(page, "navigate")
            expect(page.locator("#rotation-station")).to_have_text(str(station.order))

        now += timedelta(minutes=2)
        _arrive(first, station, now, db_guard)
        # Even a full round later the first team must still be waiting.
        now += timedelta(seconds=301)
        for seat, page in phones.items():
            _sync(page, "waiting" if seat in "ABCD" else "navigate")
        _arrive(second, station, now, db_guard)

        for number in numbers:
            elapsed = 90 if number == 4 else 0
            now += timedelta(seconds=elapsed)
            _check_round(phones, number, 300 - elapsed)
            now += timedelta(seconds=300 - elapsed)
            if number != numbers[-1]:
                for page in phones.values():
                    _sync(page, "change")
                if number == 3:
                    phones["H"].context.set_offline(True)
                now += timedelta(seconds=60)

    for page in phones.values():
        _sync(page, "finale")
        expect(page.locator("#rotation-answer")).to_be_visible()

    answer = phones["A"].locator("#rotation-answer")
    answer.fill("sourire")
    answer.press("Enter")
    # No forced reconnect here. The other seven must finish via normal polling.
    for page in phones.values():
        expect(page.locator("#rotation-solved")).to_be_visible(timeout=12_000)
        expect(page.locator("#cache-rotations")).to_have_attribute(
            "data-phase", "finished"
        )
    with db_guard:
        hunt.refresh_from_db()
        assert hunt.status == "finished"
