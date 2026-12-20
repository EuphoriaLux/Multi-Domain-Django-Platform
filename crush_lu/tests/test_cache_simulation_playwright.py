"""Run the one-screen rehearsal with a browser clock, without starting an event."""

from datetime import datetime, timedelta, timezone

import pytest
from playwright.sync_api import expect

from crush_lu.tests.test_cache_rehearsal import _make_coach
from crush_lu.tests.test_connect_chat_block_confirm_playwright import _log_in

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db(transaction=True),
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture
def rehearsal(page, live_server, monkeypatch, settings):
    monkeypatch.setenv("DJANGO_ENV", "staging")
    settings.CRUSH_CACHE_ENABLED = True
    coach = _make_coach("simulation-host")
    _log_in(page, live_server.url, coach)
    page.route("https://**", lambda route: route.abort())
    start = datetime.now(timezone.utc)
    page.clock.install(time=start)
    page.clock.pause_at(start + timedelta(seconds=2))
    path = "/en/coach/cache-rehearsal/simulation/"
    assert page.goto(live_server.url + path).status == 200
    expect(page.locator("#sim-phase")).to_have_text("Round 1 / 7")
    return page


def test_coach_rehearses_no_shows_and_can_seek(rehearsal):
    page = rehearsal
    pairs = page.locator("#sim-pairs")
    expect(pairs.locator("li")).to_have_count(4)
    expect(pairs).to_contain_text("Sophie")
    page.locator("#sim-draw").click()
    expect(page.locator("#sim-index")).to_have_text("2 / 3")
    page.locator("[data-player][value=A]").uncheck()
    expect(pairs).not_to_contain_text("Sophie")
    expect(page.locator("#sim-solo")).to_be_visible()
    expect(page.locator("#sim-meetings")).to_have_text("21")
    page.locator("#sim-jumps button").last.click()
    expect(page.locator("#sim-phase")).to_have_text("Round 7 / 7")
    expect(page.locator("#sim-market")).to_have_text("4")
    page.locator("[data-player][value=C]").uncheck()
    expect(page.locator("#sim-phase")).to_have_text("Round 1 / 5")
    expect(page.locator("#sim-solo")).to_be_hidden()
    expect(page.locator("#sim-meetings")).to_have_text("15")
    expect(pairs).not_to_contain_text("Julie")
    expect(page.locator("[data-player][value=B]")).to_be_disabled()
    expect(pairs.locator("li")).to_have_count(3)
    page.locator("#sim-next").click()
    expect(page.locator("#sim-phase")).to_have_text("Round 2 / 5")
    page.locator("[data-size='8']").click()
    expect(page.locator("#sim-meetings")).to_have_text("28")
    page.locator("#sim-reset").click()
    page.locator("[data-arrival='1']").click()
    expect(page.locator("#sim-arrived")).to_have_text("1")
    expect(pairs).to_be_hidden()
    page.locator("[data-arrival='0']").click()
    expect(page.locator("#sim-phase")).to_have_text("Round 1 / 7")
    expect(pairs).to_be_visible()


@pytest.mark.parametrize("size", [6, 7, 8])
def test_coach_clock_plays_all_four_markets(rehearsal, size):
    page = rehearsal
    root = page.locator("#cache-sim")
    page.locator(f"[data-size='{size}']").click()
    page.locator("#sim-reset").click()
    page.locator("#sim-play").click()
    for market, count in enumerate([2, 1, 1, 1] if size == 6 else [2, 2, 2, 1], 1):
        expect(page.locator("#sim-market")).to_have_text(str(market))
        expect(root).to_have_attribute("data-phase", "travel")
        page.clock.run_for(2000)
        expect(page.locator("#sim-arrived")).to_have_text("1")
        page.clock.run_for(2000)
        for turn in range(count):
            if turn:
                expect(root).to_have_attribute("data-phase", "change")
                page.clock.run_for(2000)
            expect(root).to_have_attribute("data-phase", "round")
            expect(page.locator("#sim-time")).to_have_text("5:00")
            if market == 1 and turn == 0:
                page.locator("#sim-play").click()
                page.clock.run_for(20000)
                expect(page.locator("#sim-time")).to_have_text("5:00")
                page.locator("#sim-play").click()
            page.clock.run_for(10000)
    expect(root).to_have_attribute("data-phase", "finale")
    page.locator("#sim-solution summary").click()
    expect(page.locator("#sim-solution p")).to_have_text("A smile")
    page.locator("#sim-reset").click()
    expect(page.locator("#sim-market")).to_have_text("1")


def test_player_walk_and_shared_finale_work_offline(rehearsal):
    page = rehearsal
    page.context.set_offline(True)
    page.locator("#sim-player-view").click()
    panel = page.locator("#cache-rotations")
    person = page.locator("#sim-person")
    step = page.locator("#sim-step")
    partner = panel.locator("#rotation-partner-name")
    expect(panel).to_have_attribute("data-phase", "navigate")
    expect(person).to_have_value("A")
    expect(panel.locator("#rotation-seat")).to_have_text("A")
    expect(panel.locator("#rotation-team")).to_have_text("Sapin")

    panel.locator("#rotation-start").click()
    expect(panel).to_have_attribute("data-phase", "waiting")
    expect(partner).to_be_hidden()
    step.click()
    expect(panel).to_have_attribute("data-phase", "round")
    expect(partner).to_have_text("Thomas")
    card = panel.locator("#rotation-card")
    expect(card).to_be_visible()
    first_card = card.inner_text()
    panel.locator("#rotation-draw").click()
    expect(card).not_to_have_text(first_card)

    person.select_option("B")
    expect(partner).to_have_text("Sophie")
    step.click()
    expect(panel).to_have_attribute("data-phase", "change")
    expect(card).to_be_hidden()
    step.click()
    expect(panel).to_have_attribute("data-phase", "round")
    expect(partner).to_have_text("Marc")
    step.click()
    expect(panel).to_have_attribute("data-phase", "navigate")
    expect(panel.locator("#rotation-station")).to_have_text("2")

    page.locator("#sim-player-jumps button").last.click()
    expect(panel.locator("#rotation-round")).to_have_text("7")
    step.click()
    expect(panel).to_have_attribute("data-phase", "finale")
    clue = panel.locator("#rotation-clue")
    expect(clue).to_contain_text("face to face")
    person.select_option("E")
    expect(panel.locator("#rotation-team")).to_have_text("Étoile")
    expect(clue).to_contain_text("cheese")
    answer = panel.locator("#rotation-answer")
    answer.fill("snow")
    panel.locator("#rotation-submit").click()
    expect(panel.locator("#rotation-incorrect")).to_be_visible()
    expect(panel).to_have_attribute("data-phase", "finale")
    answer.fill("smile")
    panel.locator("#rotation-submit").click()
    expect(panel).to_have_attribute("data-phase", "finished")
    expect(panel.locator("#rotation-solved")).to_be_visible()


def test_seven_player_view_matches_coach_after_reseating(rehearsal):
    page = rehearsal
    # Sophie is absent. Thomas now wears A and Emma wears F, the solo seat in round two.
    page.locator("[data-player][value=A]").uncheck()
    page.locator("#sim-jumps button").nth(1).click()
    expect(page.locator("#sim-phase")).to_have_text("Round 2 / 7")
    expect(page.locator("#sim-solo-name")).to_contain_text("Emma")
    prompt = page.locator("#sim-solo-prompt").inner_text()
    page.locator("#sim-player-view").click()
    panel = page.locator("#cache-rotations")
    expect(panel).to_have_attribute("data-phase", "round")
    expect(panel.locator("#rotation-round")).to_have_text("2")
    person = page.locator("#sim-person")
    expect(person.locator("option")).to_have_count(7)
    person.select_option("B")
    expect(panel.locator("#rotation-seat")).to_have_text("A")
    expect(panel.locator("#rotation-partner-name")).to_have_text("Marc")

    person.select_option("G")
    expect(panel.locator("#rotation-seat")).to_have_text("F")
    solo = panel.locator("[data-solo-only] strong")
    expect(solo).to_be_visible()
    expect(panel.locator("#rotation-partner-name")).to_be_hidden()
    expect(panel.locator("#rotation-card")).to_have_text(prompt)
    expect(panel.locator("#rotation-draw")).to_be_hidden()
    person.select_option("D")
    expect(solo).to_be_hidden()
    expect(panel.locator("#rotation-partner-name")).to_have_text("Thomas")
    page.locator("#sim-coach-view").click()
    expect(panel).to_be_hidden()
    expect(page.locator("#sim-phase")).to_have_text("Round 2 / 7")
