"""Six to eight independent phones sharing a Christmas walk and a server clock.

Run with pytest -m playwright -n 0 crush_lu/tests/test_cache_rotations_playwright.py
Add --browser chromium --browser-channel msedge to use a local Edge installation.
"""

import re
from contextlib import nullcontext
from datetime import timedelta
from threading import Lock
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.core.handlers.wsgi import WSGIHandler
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from playwright.sync_api import expect

from crush_lu import views_crush_cache
from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import CacheStationAttempt, CacheTeamMember
from crush_lu.services import cache_rotations
from crush_lu.tests.test_cache_gender_waitlists import _member
from crush_lu.tests.test_cache_rehearsal import _make_coach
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
SIX_PAIRS = (
    ("AB", "CD", "EF"),
    ("AC", "BE", "DF"),
    ("AD", "BF", "CE"),
    ("AE", "BD", "CF"),
    ("AF", "BC", "DE"),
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
def walk(request, client, settings, monkeypatch, live_server, new_context, db_guard):
    cache.clear()
    count = getattr(request, "param", 8)
    settings.CRUSH_CACHE_ENABLED = True
    settings.CHANNEL_LAYERS = {}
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
    # Fixed draft seats make every partner's first name independently verifiable.
    groups = ("ABCH", "DEFG") if count == 6 else ("ABCD", "EFGH")
    for team, seats in zip(teams, groups, strict=True):
        for seat, gender in zip(seats, "FFMM", strict=True):
            user = _member(f"market-{seat}", gender)
            present = seat in "ABCDEFGH"[:count]
            if present:
                players[seat] = user
            user.first_name = f"Player {seat}"
            user.save(update_fields=["first_name"])
            registration = EventRegistration.objects.create(
                event=event, user=user, status="attended" if present else "confirmed"
            )
            CacheTeamMember.objects.create(
                hunt=hunt, team=team, registration=registration
            )

    if count == 8:
        client.force_login(coach)
        response = client.post(f"/en/events/{event.pk}/cache/coach/start/")
        assert response.status_code == 302
    else:
        monkeypatch.setenv("DJANGO_ENV", "production")
        settings.CRUSH_CACHE_ENABLED = False
        MeetupEvent.objects.filter(pk=event.pk).update(
            max_participants_f=4, max_participants_m=4, max_participants_nb=0
        )
        hunt.production_beta = True
        hunt.save(update_fields=["production_beta"])
        context = new_context()
        context.route("https://**", lambda route: route.abort())
        page = context.new_page()
        _log_in(page, live_server.url, coach)
        page.goto(f"{live_server.url}/en/events/{event.pk}/cache/coach/")
        expect(page.locator("#checked-in-count")).to_have_text(str(count))
        with page.expect_response("**/cache/coach/start/") as posted:
            page.locator("button[aria-describedby='attendance-rule']").click()
        assert posted.value.status == 302
        context.close()
    with db_guard:
        hunt.refresh_from_db()
    assert hunt.is_live and hunt.started_at
    return hunt, players


def _arrive(page, station):
    # Simulate coordinates only. The phone must opt in and send its real GPS POST.
    page.context.grant_permissions(["geolocation"])
    page.context.set_geolocation(
        {
            "latitude": float(station.latitude),
            "longitude": float(station.longitude),
            "accuracy": 5,
        }
    )
    with page.expect_response("**/cache/api/position/") as fix:
        page.locator("#rotation-start").click()
    result = fix.value.json()
    assert result["arrived"], (station.order, fix.value.request.post_data_json, result)


def _sync(page, phase):
    # Exercise the normal reconnect handler instead of sleeping between polls.
    page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(page.locator("#cache-rotations")).to_have_attribute(
        "data-phase", phase, timeout=12_000
    )


def _go_on(page, step, phase):
    # The phone that taps is there at once, the others follow with their polls.
    page.locator(f"[data-go-on='{step}']").click()
    expect(page.locator("#cache-rotations")).to_have_attribute(
        "data-phase", phase, timeout=12_000
    )


def _check_round(phones, number, seconds_left):
    for seat, page in phones.items():
        if number == 4 and seat == "H":
            # The other seven have already started the next round.
            page.context.set_offline(False)
            page.reload()
        _sync(page, "round")
        panel = page.locator("#cache-rotations")
        expect(panel).to_have_attribute("data-round", str(number))
        expect(panel).to_have_attribute("data-seat", seat)
        expect(page.locator("#rotation-total")).to_have_text(
            "5" if len(phones) == 6 else "7"
        )
        timer = page.locator("#rotation-timer")
        expect(timer).to_be_visible()
        # Allow for transit and rendering, but a reload must not reset the clock.
        for _ in range(20):
            minutes, seconds = map(int, timer.inner_text().split(":"))
            shown = minutes * 60 + seconds
            if shown <= seconds_left:
                break
            # A phone that had polled before the clock was turned.
            page.wait_for_timeout(250)
        assert seconds_left - 10 <= shown <= seconds_left
    _check_partners(phones, number)


def _check_waits_for_a_tap(phones, number):
    for page in phones.values():
        _sync(page, "change")
        expect(page.locator("#cache-rotations")).to_have_attribute(
            "data-round", str(number)
        )
        expect(page.locator("#rotation-clock")).to_be_hidden()
        expect(page.locator("#rotation-title")).to_be_hidden()
        expect(page.locator("[data-go-on='start_round']")).to_be_visible()
    _check_partners(phones, number, changing=True)


def _check_partners(phones, number, *, changing=False):
    pairs = SIX_PAIRS if len(phones) == 6 else PAIRS
    for a, b in pairs[number - 1]:
        for own, partner in ((a, b), (b, a)):
            if own not in phones:
                continue
            page = phones[own]
            panel = page.locator("#cache-rotations")
            letter = page.locator("#rotation-partner-seat")
            name = page.locator("#rotation-partner-name")
            solo = page.locator("[data-solo-only] strong")
            if partner not in phones:
                expect(panel).to_have_attribute("data-solo", "true")
                expect(solo).to_be_visible()
                expect(letter).to_be_hidden()
                expect(name).to_have_text("")
                if not changing:
                    expect(page.locator("#rotation-card")).to_be_visible()
                    expect(page.locator("#rotation-draw")).to_be_hidden()
                continue
            expect(solo).to_be_hidden()
            expect(letter).to_be_visible()
            expect(letter).to_have_text(partner)
            expect(name).to_have_text(f"Player {partner}")


def test_eight_phones_share_all_seven_rounds(
    walk, live_server, monkeypatch, db_guard, new_context, is_firefox
):
    _play(walk, live_server, monkeypatch, db_guard, new_context, is_firefox)


@pytest.mark.parametrize("walk", [6, 7], indirect=True)
def test_checked_in_phones_share_the_shorter_roster(
    walk, live_server, monkeypatch, db_guard, new_context, is_firefox
):
    _play(walk, live_server, monkeypatch, db_guard, new_context, is_firefox)


def _play(walk, live_server, monkeypatch, db_guard, new_context, is_firefox):
    hunt, players = walk
    # Only GPS arrivals and rotations see this clock. Sessions, CSRF, the
    # live server and the real JS polling loop retain their normal clocks.
    now = hunt.started_at
    monkeypatch.setattr(cache_rotations, "now", lambda: now)
    monkeypatch.setattr(views_crush_cache, "timezone", SimpleNamespace(now=lambda: now))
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

    if len(phones) == 6:
        rounds = ((1, 2), (3,), (4,), (5,))
        first_team, second_team = "ABC", "DEF"
    else:
        rounds = ((1, 2), (3, 4), (5, 6), (7,))
        first_team, second_team = "ABCD", "EFGH"[: len(phones) - 4]
    for station, numbers in zip(stations, rounds, strict=True):
        for page in phones.values():
            _sync(page, "navigate")
            expect(page.locator("#rotation-station")).to_have_text(str(station.order))

        now += timedelta(minutes=2)
        # Rotate navigators. The accelerated walk otherwise reuses a browser
        # GPS reading cached up to three real seconds at the previous market.
        index = station.order - 1
        _arrive(phones[first_team[index % len(first_team)]], station)
        # Even a full round later the first team must still be waiting.
        now += timedelta(seconds=301)
        for seat, page in phones.items():
            _sync(page, "waiting" if seat in first_team else "navigate")
        _arrive(phones[second_team[index % len(second_team)]], station)

        for number in numbers:
            _check_waits_for_a_tap(phones, number)
            # The group takes its time, and nothing starts without it.
            now += timedelta(minutes=20)
            _check_waits_for_a_tap(phones, number)
            if number == 4 and "H" in phones:
                phones["H"].context.set_offline(True)
            _go_on(phones["ABCDEF"[number % 6]], "start_round", "round")
            elapsed = 90 if number == 4 and "H" in phones else 0
            now += timedelta(seconds=elapsed)
            _check_round(phones, number, 300 - elapsed)
            now += timedelta(seconds=300 - elapsed)

        if station.order < 4:
            for page in phones.values():
                _sync(page, "leave")
            now += timedelta(minutes=20)
            for page in phones.values():
                _sync(page, "leave")
                expect(page.locator("#rotation-station")).to_have_text(
                    str(station.order)
                )
            _go_on(phones["F"], "leave_station", "navigate")

    for page in phones.values():
        _sync(page, "finale")
        expect(page.locator("#rotation-answer")).to_be_visible()

    answer = phones["A"].locator("#rotation-answer")
    answer.fill("sourire")
    answer.press("Enter")
    # No forced reconnect here. The other phones must finish via normal polling.
    for page in phones.values():
        expect(page.locator("#rotation-solved")).to_be_visible(timeout=12_000)
        expect(page.locator("#cache-rotations")).to_have_attribute(
            "data-phase", "finished"
        )
    with db_guard:
        hunt.refresh_from_db()
        assert hunt.status == "finished"


def test_the_coach_page_offers_the_next_step(
    walk, live_server, monkeypatch, db_guard, new_context
):
    hunt, _players = walk
    now = hunt.started_at
    monkeypatch.setattr(cache_rotations, "now", lambda: now)
    first = hunt.ordered_stations().first()
    context = new_context()
    context.route("https://**", lambda route: route.abort())
    page = context.new_page()
    _log_in(page, live_server.url, hunt.created_by)
    page.goto(f"{live_server.url}/en/events/{hunt.event_id}/cache/coach/")
    title = page.locator("#coach-rotation-title")
    timer = page.locator("#coach-rotation-timer")
    start = page.get_by_role("button", name="Start the round")
    leave = page.get_by_role("button", name="Go to the next market")
    expect(title).to_have_text("Teams here 0 / 2")
    expect(start).to_be_hidden()
    expect(leave).to_be_hidden()

    with db_guard:
        for team in hunt.teams.all():
            CacheStationAttempt.objects.create(team=team, station=first, arrived_at=now)
    for number in (1, 2):
        expect(title).to_contain_text(f"Round {number} / 7", timeout=12_000)
        expect(start).to_be_visible(timeout=12_000)
        expect(timer).to_have_text("")
        with page.expect_navigation():
            start.click()
        expect(timer).to_have_text(re.compile("0(5:00|4:5.)"))
        expect(start).to_be_hidden()
        now += timedelta(minutes=5)
    expect(leave).to_be_visible(timeout=12_000)
    with page.expect_navigation():
        leave.click()
    expect(title).to_have_text("Teams here 0 / 2")
    expect(leave).to_be_hidden()
