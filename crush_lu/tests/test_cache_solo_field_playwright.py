"""One mobile browser walks the four markets with no other players or server GPS."""

from datetime import datetime, timedelta, timezone

import pytest
from playwright.sync_api import expect

from crush_lu.services.cache_christmas import MARKETS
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


@pytest.fixture
def field(page, live_server, monkeypatch, settings):
    monkeypatch.setenv("DJANGO_ENV", "staging")
    settings.CRUSH_CACHE_ENABLED = True
    _log_in(page, live_server.url, _make_coach("solo-walker"))
    page.route("https://**", lambda route: route.abort())
    page.context.grant_permissions(["geolocation"])
    now = datetime.now(timezone.utc)
    page.clock.install(time=now)
    page.clock.pause_at(now + timedelta(seconds=2))
    path = "/en/coach/cache-rehearsal/solo/"
    assert page.goto(live_server.url + path).status == 200
    expect(page.locator("#cache-rotations")).to_have_attribute("data-phase", "navigate")
    return page


def _position(page, market, accuracy=5):
    page.context.set_geolocation(
        {
            "latitude": float(market[2]),
            "longitude": float(market[3]),
            "accuracy": accuracy,
        }
    )


def test_solo_phone_visits_every_market_and_meets_seven_partners(field):
    page = field
    panel = page.locator("#cache-rotations")
    expect(panel.locator("#rotation-seat")).to_have_text("A")
    # Once the page loads the entire walk must work offline. Also catch
    # attempts to upload locations or submit answers to a live event.
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.context.set_offline(True)
    for station, market in enumerate(MARKETS, 1):
        expect(panel).to_have_attribute("data-phase", "navigate")
        expect(panel.locator("#rotation-station")).to_have_text(str(station))
        expect(panel.locator("#rotation-place")).to_contain_text(market[0])
        _position(page, market)
        # Walking has no simulated deadline, even when already at the target.
        page.clock.run_for(20000)
        expect(panel).to_have_attribute("data-phase", "navigate")
        panel.locator("#rotation-start").click()
        for index, number in enumerate(market[5]):
            if index:
                expect(panel).to_have_attribute("data-phase", "change")
                page.clock.run_for(2000)
            expect(panel).to_have_attribute("data-phase", "round")
            expect(panel).to_have_attribute("data-round", str(number))
            expect(panel.locator("#rotation-partner-seat")).to_have_text(
                "ABCDEFGH"[number]
            )
            expect(panel.locator("#rotation-partner-name")).to_be_visible()
            expect(panel.locator("#rotation-title")).to_be_visible()
            page.clock.run_for(10200)

    expect(panel).to_have_attribute("data-phase", "finale")
    panel.locator("#rotation-answer").fill("sourire")
    panel.locator("#rotation-submit").click()
    expect(panel).to_have_attribute("data-phase", "finished")
    assert not [
        url for url in requests if "/cache/" in url or "/cache-rehearsal/" in url
    ]


def test_solo_gps_stop_resume_and_manual_timer_controls(field):
    page = field
    panel = page.locator("#cache-rotations")
    start = panel.locator("#rotation-start")
    _position(page, MARKETS[1])
    start.click()
    expect(panel.locator("#rotation-distance")).to_contain_text("m")
    expect(panel.locator("#rotation-needle")).to_have_attribute("opacity", "1")
    # A bad fix at the correct coordinates must not start a conversation.
    _position(page, MARKETS[0], accuracy=500)
    expect(panel.locator('[data-gps="weak"]')).to_be_visible()
    expect(panel).to_have_attribute("data-phase", "navigate")
    panel.locator("#rotation-stop").click()
    _position(page, MARKETS[0])
    page.clock.run_for(20000)
    expect(panel).to_have_attribute("data-phase", "navigate")
    start.click()
    expect(panel).to_have_attribute("data-phase", "round")
    expect(panel.locator("#rotation-partner-name")).to_have_text("Thomas")
    pause = page.locator("#solo-pause")
    pause.click()
    timer = panel.locator("#rotation-timer")
    paused = timer.inner_text()
    page.clock.run_for(20000)
    expect(panel).to_have_attribute("data-round", "1")
    expect(timer).to_have_text(paused)
    pause.click()
    step = page.locator("#solo-next")
    step.click()
    expect(panel).to_have_attribute("data-phase", "change")
    step.click()
    expect(panel).to_have_attribute("data-phase", "round")
    expect(panel).to_have_attribute("data-round", "2")
    step.click()
    expect(panel).to_have_attribute("data-phase", "navigate")
    page.reload()
    expect(panel.locator("#rotation-station")).to_have_text("2")
    expect(start).to_be_visible()
    page.locator("#solo-reset").click()
    expect(panel.locator("#rotation-station")).to_have_text("1")


def test_no_sensor_requires_explicit_manual_arrival(field):
    page = field
    page.add_init_script(
        "Object.defineProperty(navigator,'geolocation',{value:undefined})"
    )
    page.reload()
    panel = page.locator("#cache-rotations")
    panel.locator("#rotation-start").click()
    expect(panel.locator('[data-gps="unavailable"]')).to_be_visible()
    page.clock.run_for(20000)
    expect(panel).to_have_attribute("data-phase", "navigate")
    page.locator("#solo-manual").click()
    expect(panel).to_have_attribute("data-phase", "round")
    expect(panel).to_have_attribute("data-round", "1")
