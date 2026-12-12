"""Browser check of the unified verification screens, mobile, EN/FR/DE.

Screens: the member dashboard bar, Crush ID checks, the coach member overview
and the door check-in row (gold appears on a coach check-in, leaves on undo).
Screenshots go to ``SCREENSHOT_DIR`` (default ``screenshots/verification``).
"""

import os
from pathlib import Path

import pytest
from django.core.cache import cache
from django.utils import timezone
from playwright.sync_api import expect

from crush_lu.models import CrushProfile, EventRegistration
from crush_lu.tests.real_person_check_helpers import make_coach, make_member
from crush_lu.tests.test_crush_connect import _grant_consent
from crush_lu.tests.test_event_lobby import _make_event
from crush_lu.tests.test_verification_funnel_playwright import login

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]

PORTRAIT = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 400">'
    '<rect width="320" height="400" fill="#8064ac"/>'
    '<circle cx="160" cy="158" r="63" fill="#efe9ff"/>'
    '<circle cx="160" cy="367" r="127" fill="#efe9ff"/></svg>'
)


def _setup(page, live_server, settings):
    cache.clear()
    settings.DEBUG = True
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.AZURE_ACCOUNT_NAME = ""
    url = live_server.url.replace("localhost", "crush.localhost")
    settings.CSRF_TRUSTED_ORIGINS = [url]
    page.set_viewport_size({"width": 390, "height": 900})
    page.emulate_media(reduced_motion="reduce")
    page.set_default_timeout(15000)
    page.route(
        "**/photo*/**",
        lambda route: route.fulfill(content_type="image/svg+xml", body=PORTRAIT),
    )
    out = Path(os.environ.get("SCREENSHOT_DIR", "screenshots/verification"))
    out.mkdir(parents=True, exist_ok=True)
    return url, out


def _decline_cookies(page):
    button = page.locator("#cookie-btn-decline")
    if button.count() and button.first.is_visible():
        button.first.click()


def test_member_and_coach_screens(page, live_server, settings):
    url, out = _setup(page, live_server, settings)
    coach = make_coach("anna_coach")
    _grant_consent(coach.user)
    gold = make_member("lea", gender="F")
    CrushProfile.objects.filter(user=gold).update(verification_method="coach_call")
    # The evidence a coach check-in leaves (the scan itself is covered by the
    # unit tests; Django's test client cannot run inside Playwright's loop).
    EventRegistration.objects.create(
        event=_make_event(),
        user=gold,
        status="attended",
        checked_in_at=timezone.now(),
        checkin_scanned_by_coach=coach,
    )
    plain = make_member("marc", gender="M")

    for who, user in (("gold", gold), ("luxid", plain)):
        page.context.clear_cookies()
        login(page.context, url, user)
        for lang in ("en", "fr", "de"):
            page.goto(f"{url}/{lang}/dashboard/")
            _decline_cookies(page)
            bar = page.locator("[data-crush-id-link]").first.locator("xpath=..")
            expect(bar).to_be_visible()
            bar.screenshot(path=str(out / f"dashboard-{who}-{lang}.png"))
            page.goto(f"{url}/{lang}/id/")
            checks = page.locator("#crush-id-checks").locator("xpath=..")
            expect(checks).to_be_visible()
            checks.screenshot(path=str(out / f"crush-id-{who}-{lang}.png"))

    page.context.clear_cookies()
    login(page.context, url, coach.user)
    for lang in ("en", "fr", "de"):
        page.goto(f"{url}/{lang}/coach/member/{gold.pk}/")
        _decline_cookies(page)
        overview = page.locator("[data-verification-overview]")
        expect(overview.locator('[data-overview-check="met"]')).to_have_attribute(
            "data-complete", "true"
        )
        overview.screenshot(path=str(out / f"coach-overview-{lang}.png"))


def test_door_row_updates_on_check_in_and_undo(page, live_server, settings):
    url, out = _setup(page, live_server, settings)
    coach = make_coach("door_coach")
    _grant_consent(coach.user)
    member = make_member("sophie", gender="F")
    event = _make_event()
    reg = EventRegistration.objects.create(event=event, user=member, status="confirmed")
    login(page.context, url, coach.user)
    page.goto(f"{url}/en/coach/events/{event.pk}/checkin/")
    _decline_cookies(page)
    row = page.locator(f"#manual-reg-{reg.pk}")
    expect(row.locator('[data-trust-pill="luxid"]')).to_be_visible()
    expect(row.locator('[data-trust-pill="met"]')).to_have_count(0)
    row.screenshot(path=str(out / "checkin-before-en.png"))

    row.get_by_role("button", name="Check In").click()
    expect(row.locator('[data-trust-pill="met"]')).to_be_visible()
    row.screenshot(path=str(out / "checkin-after-en.png"))

    page.once("dialog", lambda dialog: dialog.accept())
    row.locator("button", has_text="Undo").first.click()
    expect(row.locator('[data-trust-pill="met"]')).to_have_count(0)
    row.screenshot(path=str(out / "checkin-undone-en.png"))
