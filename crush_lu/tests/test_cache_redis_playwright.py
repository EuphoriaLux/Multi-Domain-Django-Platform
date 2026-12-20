"""Opt-in real Channels/Redis integration. Run with a disposable loopback Redis.

Set CRUSH_CACHE_TEST_REDIS_PORT, then run pytest -m playwright -n 0 on this file.
Only the clocks' durations and GPS readings are simulated, never the sockets.
"""

import json
import time
from collections import defaultdict
from datetime import timedelta

import pytest
from django.utils import timezone
from playwright.sync_api import expect
from redis import Redis

from crush_lu.services import cache_rotations
from crush_lu.tests.cache_redis_server import redis_server  # noqa: F401
from crush_lu.tests.test_cache_rotations_playwright import (
    PAIRS,
    _arrive,
    _build_walk,
    _check_partners,
)
from crush_lu.tests.test_connect_chat_block_confirm_playwright import _log_in

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.django_db(transaction=True),
    pytest.mark.urls("azureproject.urls_crush"),
    pytest.mark.browser_context_args(
        viewport={"width": 390, "height": 844}, has_touch=True, service_workers="block"
    ),
]


def test_eight_phones_with_redis(
    redis_server, settings, monkeypatch, new_context, is_firefox  # noqa: F811
):
    settings.CRUSH_CACHE_ENABLED = True
    monkeypatch.setattr(cache_rotations, "ROUND_SECONDS", 9)
    monkeypatch.setattr(cache_rotations, "CHANGE_SECONDS", 4)
    hunt, players, coach = _build_walk(8)
    stations = list(hunt.ordered_stations())
    base = redis_server.url
    frames = defaultdict(list)

    def visit(seat, user, path):
        context = new_context(is_mobile=not is_firefox)
        context.route("https://**", lambda route: route.abort())
        page = context.new_page()
        _log_in(page, base, user)

        def watch(socket):
            if socket.url.endswith(f"/ws/cache/{hunt.pk}/"):
                socket.on(
                    "framereceived", lambda raw: frames[seat].append(json.loads(raw))
                )

        page.on("websocket", watch)
        language = "fr" if seat in "ACEG" else "en"
        url = f"{base}/{language}/events/{hunt.event_id}/cache/{path}"
        assert page.goto(url).status == 200
        return page

    phones = {seat: visit(seat, user, "") for seat, user in players.items()}
    dashboard = visit("coach", coach, "coach/")
    for seat in phones:
        assert any(f["type"] == "state" for f in frames[seat]), (seat, frames[seat])
    dashboard.locator("form[action$='/cache/coach/start/'] button").click()
    for seat, page in phones.items():
        expect(page.locator("#cache-rotations")).to_have_attribute(
            "data-phase", "navigate", timeout=20000
        )
        assert any(
            f["type"] == "status" and f["data"]["status"] == "live"
            for f in frames[seat]
        ), seat
    expect(dashboard.locator("#coach-rotation")).to_be_visible(timeout=12000)

    # Count the actual Redis subscribers, including the coach-only GPS group.
    group = f"{redis_server.prefix}:group:cache_{hunt.pk}"
    with Redis.from_url(redis_server.redis_url) as redis:
        expect(dashboard.locator("#coach-rotation-title")).to_contain_text("0 / 2")
        assert redis.zcard(group) == 9
        assert redis.zcard(group + "_coach") == 1
        print("Redis group: 8 players + coach. GPS group: coach only.", flush=True)

    # Suspend B's browser clock. Advance only enough for the short message
    # debounce after each server event. A 4s polling loop cannot pass this.
    passive = phones["B"]
    start = timezone.now()
    passive.clock.install(time=start)
    passive.clock.pause_at(start + timedelta(seconds=1))
    passive.reload()
    expect(passive.locator("#cache-rotations")).to_have_attribute(
        "data-phase", "navigate"
    )

    def check_phase(phase, number=None):
        for seat in "ACDEFGHB":
            page = phones[seat]
            if seat == "B":
                page.clock.run_for(150)
            panel = page.locator("#cache-rotations")
            expect(panel).to_have_attribute("data-phase", phase, timeout=16000)
            if number is not None:
                expect(panel).to_have_attribute("data-round", str(number))

    for station, numbers in zip(stations, ((1, 2), (3, 4), (5, 6), (7,)), strict=True):
        if station.order > 1:
            check_phase("navigate")
        _arrive(phones["A"], station)
        expect(phones["C"].locator("#cache-rotations")).to_have_attribute(
            "data-phase", "waiting"
        )
        passive.clock.run_for(150)
        expect(passive.locator("#cache-rotations")).to_have_attribute(
            "data-phase", "waiting"
        )
        _arrive(phones["E"], station)
        for turn, number in enumerate(numbers):
            if turn:
                check_phase("change", number)
                _check_partners(phones, number, changing=True)
            check_phase("round", number)
            _check_partners(phones, number)
            expect(dashboard.locator("#coach-rotation-pairs")).to_have_text(
                "  ·  ".join("–".join(pair) for pair in PAIRS[number - 1])
            )
            if number == 3:
                # A fresh socket during a market must restore future deadlines
                # directly from persisted arrivals without another GPS fix.
                before = sum(f["type"] == "state" for f in frames["H"])
                phone = phones["H"]
                phone.context.set_offline(True)
                with phone.expect_websocket(
                    lambda ws: ws.url.endswith(f"/ws/cache/{hunt.pk}/"), timeout=6000
                ) as reopened:
                    phone.context.set_offline(False)
                if sum(f["type"] == "state" for f in frames["H"]) == before:
                    reopened.value.wait_for_event("framereceived", timeout=6000)
                expect(phones["H"].locator("#cache-rotations")).to_have_attribute(
                    "data-round", "3"
                )
                assert sum(f["type"] == "state" for f in frames["H"]) > before
                print("Player H reconnected without reloading.", flush=True)
            print(
                f"Market {station.order}, round {number}: all 8 partners verified.",
                flush=True,
            )

    check_phase("finale")
    answer = phones["A"].locator("#rotation-answer")
    answer.fill("sourire")
    answer.press("Enter")
    check_phase("finished")
    for seat, page in phones.items():
        expect(page.locator("#rotation-solved")).to_be_visible()
        assert not any(f["type"] == "position" for f in frames[seat])
        reasons = []
        for f in frames[seat]:
            if f["type"] == "rotation":
                assert set(f["data"]) == {"reason"}
                reasons.append(f["data"]["reason"])
        assert reasons.count("arrival") == 8, (seat, reasons)
        assert reasons.count("market") == 3, (seat, reasons)
        assert reasons.count("boundary") == 10, (seat, reasons)
    assert any(f["type"] == "position" for f in frames["coach"])
    hunt.refresh_from_db()
    assert hunt.status == "finished"
    print("Finale solved on 8 phones. 28 pairs. No player received GPS.", flush=True)
    for page in [*phones.values(), dashboard]:
        page.close()
    with Redis.from_url(redis_server.redis_url) as redis:
        deadline = time.monotonic() + 6
        while redis.zcard(group) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert redis.zcard(group) == redis.zcard(group + "_coach") == 0
