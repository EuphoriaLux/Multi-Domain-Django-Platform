"""Exercise the shared staging simulation with a coach and eight virtual players.

Opt in with CRUSH_CACHE_TEST_REDIS_PORT and run pytest -m playwright -n 0.
"""

import json

import pytest
from django_redis.cache import RedisCache
from playwright.sync_api import expect
from redis import Redis

from crush_lu import consumers_cache_simulation
from crush_lu.tests.cache_redis_server import redis_server  # noqa: F401
from crush_lu.tests.test_cache_rehearsal import _make_coach
from crush_lu.tests.test_cache_rotations_playwright import PAIRS, SIX_PAIRS
from crush_lu.tests.test_connect_chat_block_confirm_playwright import _log_in

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db(transaction=True),
    pytest.mark.urls("azureproject.urls_crush"),
    pytest.mark.browser_context_args(service_workers="block"),
]


def _connected(page):
    expect(page.locator("#sim-connection")).to_have_attribute(
        "data-status", "connected", timeout=12000
    )


def _check_round(phones, number):
    pairs = SIX_PAIRS if len(phones) == 6 else PAIRS
    for first, second in pairs[number - 1]:
        for seat, partner in ((first, second), (second, first)):
            if seat not in phones:
                continue
            panel = phones[seat].locator("#cache-rotations")
            expect(panel).to_have_attribute("data-phase", "round")
            expect(panel).to_have_attribute("data-round", str(number))
            expect(panel).to_have_attribute("data-seat", seat)
            expect(panel.locator("#rotation-total")).to_have_text(str(len(pairs)))
            if partner in phones:
                expect(panel.locator("#rotation-partner-seat")).to_have_text(partner)
                expect(panel.locator("#rotation-partner-name")).to_be_visible()
            else:
                expect(panel.locator("[data-solo-only] strong")).to_be_visible()
                expect(panel.locator("#rotation-partner-name")).to_be_hidden()
                expect(panel.locator("#rotation-card")).to_be_visible()


def test_shared_rehearsal_in_nine_tabs(
    redis_server, settings, monkeypatch, new_context  # noqa: F811
):
    monkeypatch.setenv("DJANGO_ENV", "staging")
    settings.CRUSH_CACHE_ENABLED = True
    # Give the rehearsal its own temporary Redis keys, separate from sessions
    # and from pytest's regular Django cache, just like the channel group.
    rehearsal_cache = RedisCache(
        redis_server.redis_url, {"KEY_PREFIX": redis_server.prefix}
    )
    monkeypatch.setattr(consumers_cache_simulation, "cache", rehearsal_cache)
    context = new_context()
    context.route("https://**", lambda route: route.abort())
    coach = context.new_page()
    host = _make_coach("shared-simulation-host")
    _log_in(coach, redis_server.url, host)
    url = redis_server.url + "/fr/coach/cache-rehearsal/simulation/"
    with coach.expect_websocket(
        lambda ws: ws.url.endswith("/ws/cache/simulation/")
    ) as channel:
        assert coach.goto(url).status == 200
    _connected(coach)
    expect(coach.locator("#sim-count")).to_have_text("8")

    # Open the actual link, then reuse the same authenticated browser session.
    link = coach.locator("#sim-open-player")
    expect(link).to_have_attribute("target", "_blank")
    with context.expect_page() as popup:
        link.click()
    player = popup.value
    expect(player).to_have_url(url + "?player=A")
    phones = {"A": player}
    for seat in "ABCDEFGH":
        if seat != "A":
            phones[seat] = context.new_page()
            assert phones[seat].goto(f"{url}?player={seat}").status == 200
        _connected(phones[seat])
        expect(phones[seat].locator("#sim-person")).to_have_value(seat)
        expect(phones[seat].locator("#cache-rotations")).to_be_visible()

    group = f"{redis_server.prefix}:group:cache_simulation.coach.{host.pk}"
    with Redis.from_url(redis_server.redis_url) as broker:
        assert broker.zcard(group) == 9

    coach.locator("#sim-reset").click()
    for tab in phones.values():
        expect(tab.locator("#cache-rotations")).to_have_attribute(
            "data-phase", "navigate"
        )

    # Verify a real broker message on the coach tab as well as both team views.
    def first_arrival(raw):
        frame = json.loads(raw)
        return frame["type"] == "state" and frame["state"]["arrived"] == [True, False]

    with channel.value.expect_event("framereceived", predicate=first_arrival):
        player.locator("#rotation-start").click()
    expect(coach.locator("#sim-arrived")).to_have_text("1")
    expect(phones["B"].locator("#cache-rotations")).to_have_attribute(
        "data-phase", "waiting"
    )
    expect(phones["E"].locator("#cache-rotations")).to_have_attribute(
        "data-phase", "navigate"
    )
    player.locator("#sim-other-arrival").click()
    expect(coach.locator("#cache-sim")).to_have_attribute("data-phase", "round")
    _check_round(phones, 1)

    # Two teams tap before either receives the other team's update.
    coach.locator("#sim-reset").click()
    for seat in "AE":
        expect(phones[seat].locator("#rotation-start")).to_be_visible()
    for seat in "AE":
        phones[seat].locator("#rotation-start").click()
    expect(coach.locator("#cache-sim")).to_have_attribute("data-phase", "round")
    _check_round(phones, 1)

    # The first cross-team round changes everyone. Changing the viewer is local.
    coach.locator("#sim-jumps button").nth(3).click()
    _check_round(phones, 4)
    person = player.locator("#sim-person")
    person.select_option("D")
    expect(player.locator("#rotation-partner-seat")).to_have_text("H")
    expect(phones["H"].locator("#sim-person")).to_have_value("H")
    expect(phones["H"].locator("#rotation-partner-seat")).to_have_text("D")
    person.select_option("A")
    expect(player.locator("#rotation-partner-seat")).to_have_text("E")

    # Start on the dashboard and pause on a player. Compare the paused clock
    # after reconnecting, without freezing the server or assuming English labels.
    play = coach.locator("#sim-play")
    fast = player.locator("#sim-fast")
    timer = player.locator("#rotation-timer")
    initial_label = play.inner_text()
    initial_time = timer.inner_text()
    play.click()
    expect(fast).not_to_have_text(initial_label)
    expect(timer).not_to_have_text(initial_time)
    fast.click()
    expect(play).to_have_text(initial_label)
    paused = timer.inner_text()
    expect(phones["G"].locator("#rotation-timer")).to_have_text(paused)
    player.reload()
    _connected(player)
    expect(timer).to_have_text(paused)
    expect(player.locator("#cache-rotations")).to_have_attribute("data-round", "4")
    expect(player.locator("#rotation-partner-seat")).to_have_text("E")

    # Seven keeps seven rounds with one solo. Six needs only five rounds.
    coach.locator("[data-size='7']").click()
    expect(person.locator("option")).to_have_count(7)
    coach.locator("#sim-jumps button").nth(1).click()
    _check_round({seat: phones[seat] for seat in "ABCDEFG"}, 2)
    prompt = coach.locator("#sim-solo-prompt").inner_text()
    expect(phones["F"].locator("#rotation-card")).to_have_text(prompt)
    coach.locator("[data-size='6']").click()
    expect(person.locator("option")).to_have_count(6)
    expect(coach.locator("#sim-jumps button")).to_have_count(5)
    coach.locator("#sim-jumps button").last.click()
    _check_round({seat: phones[seat] for seat in "ABCDEF"}, 5)
    coach.reload()
    _connected(coach)
    expect(coach.locator("#sim-count")).to_have_text("6")
    expect(coach.locator("#cache-sim")).to_have_attribute("data-number", "5")
    expect(coach.locator("#sim-market")).to_have_text("4")
    coach.locator("#sim-next").click()
    expect(player.locator("#cache-rotations")).to_have_attribute("data-phase", "finale")
    player.locator("#rotation-answer").fill("sourire")
    player.locator("#rotation-submit").click()
    expect(phones["B"].locator("#rotation-solved")).to_be_visible()
    expect(coach.locator("#sim-solution[open]")).to_be_visible()
    coach.locator("#sim-reset").click()
    expect(player.locator("#cache-rotations")).to_have_attribute(
        "data-phase", "navigate"
    )
