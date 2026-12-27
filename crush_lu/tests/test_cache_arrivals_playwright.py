"""A coach confirms a team by hand, and the players' phone opens by itself.

Run with pytest -m playwright -n 0 crush_lu/tests/test_cache_arrivals_playwright.py
"""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone
from playwright.sync_api import expect

from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import (
    CacheChallenge,
    CacheHunt,
    CacheStation,
    CacheTeam,
    CacheTeamMember,
    CacheTeamProgress,
)
from crush_lu.tests.test_cache_gender_waitlists import _member
from crush_lu.tests.test_cache_rehearsal import _make_coach
from crush_lu.tests.test_cache_rotations_playwright import db_guard  # noqa: F401
from crush_lu.tests.test_connect_chat_block_confirm_playwright import _log_in

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db(transaction=True),
    pytest.mark.urls("azureproject.urls_crush"),
    pytest.mark.browser_context_args(
        viewport={"width": 390, "height": 844}, has_touch=True, service_workers="block"
    ),
]


@pytest.fixture
def hunt(settings, db_guard):  # noqa: F811
    cache.clear()
    settings.CRUSH_CACHE_ENABLED = True
    settings.CHANNEL_LAYERS = {}
    coach = _make_coach("quest-coach")
    event = MeetupEvent.objects.create(
        title="Old Town evening",
        description="A team hunt",
        event_type="crush_cache",
        date_time=timezone.now(),
        registration_deadline=timezone.now() - timedelta(hours=1),
        location="Luxembourg",
        address="Place d'Armes",
        max_participants=20,
        is_published=True,
    )
    event.coaches.add(coach.crushcoach)
    hunt = CacheHunt.objects.create(
        event=event, title="Old Town Hunt", status="live", created_by=coach
    )
    for order, (name, lat, lng) in enumerate(
        (("Gëlle Fra", 49.60972, 6.12917), ("Pont Adolphe", 49.6075, 6.12722)), 1
    ):
        station = CacheStation.objects.create(
            hunt=hunt, order=order, name=name, latitude=lat, longitude=lng
        )
        CacheChallenge.objects.create(
            station=station,
            challenge_order=1,
            challenge_type="open_text",
            question=f"What do you see at {name}?",
        )
    first = hunt.ordered_stations().first()
    for name, color, distance in (
        ("Explorers", "#8b5cf6", 0.0013),
        ("Night Owls", "#ec4899", None),
    ):
        team = CacheTeam.objects.create(hunt=hunt, name=name, color=color)
        registration = EventRegistration.objects.create(
            event=event, user=_member(name.replace(" ", ""), "F"), status="attended"
        )
        CacheTeamMember.objects.create(hunt=hunt, team=team, registration=registration)
        CacheTeamProgress.objects.create(
            team=team,
            current_station=first,
            last_lat=float(first.latitude) + distance if distance else None,
            last_lng=first.longitude if distance else None,
        )
    return hunt


def test_coach_confirms_an_arrival_and_the_phone_opens(
    hunt, live_server, new_context, db_guard  # noqa: F811
):
    owls = hunt.teams.get(name="Night Owls")
    first, second = hunt.ordered_stations()
    pages = []
    for user in (hunt.created_by, owls.members.get().registration.user):
        context = new_context()
        context.route("https://**", lambda route: route.abort())
        page = context.new_page()
        _log_in(page, live_server.url, user)
        pages.append(page)
    coach, phone = pages
    phone.clock.install()
    base = f"{live_server.url}/en/events/{hunt.event_id}/cache/"
    phone.goto(base + "play/")
    expect(phone.get_by_text("What do you see at Gëlle Fra?")).to_have_count(0)

    coach.goto(base + "coach/")
    rows = coach.locator("#on-the-way-rows form")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("145 m away")
    expect(rows.nth(1)).to_contain_text("No GPS signal yet")

    # Nothing is confirmed without the second tap.
    rows.nth(1).get_by_role("button").click()
    sheet = coach.locator("dialog[open]")
    expect(sheet).to_contain_text("Is Night Owls at Gëlle Fra?")
    coach.keyboard.press("Escape")
    expect(rows).to_have_count(2)
    rows.nth(1).get_by_role("button").click()
    with coach.expect_navigation():
        sheet.get_by_role("button", name="Mark as arrived").click()
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("Explorers")

    phone.clock.fast_forward(21_000)
    expect(phone.get_by_text("What do you see at Gëlle Fra?")).to_be_visible()

    # The rows follow the teams without a reload.
    coach.evaluate("window.sameDocument = true")
    with db_guard:
        CacheTeamProgress.objects.filter(team=owls).update(current_station=second)
        CacheTeamProgress.objects.exclude(team=owls).update(last_lat=first.latitude)
    expect(rows).to_have_count(2, timeout=15_000)
    expect(rows.nth(0)).to_contain_text("0 m away")
    expect(rows.nth(1)).to_contain_text("Pont Adolphe")
    rows.nth(1).get_by_role("button").click()
    expect(sheet).to_contain_text("Is Night Owls at Pont Adolphe?")
    with coach.expect_navigation():
        sheet.get_by_role("button", name="Mark as arrived").click()
    with db_guard:
        assert second.attempts.get(team=owls).is_unlocked
