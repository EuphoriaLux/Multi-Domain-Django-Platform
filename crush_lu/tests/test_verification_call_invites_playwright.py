"""One French verification appointment in independent coach and member sessions."""

from datetime import timedelta
from pathlib import Path

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from playwright.sync_api import expect

from crush_lu.models import CrushProfile, ScreeningSlot
from crush_lu.tests.real_person_check_helpers import make_coach
from crush_lu.tests.test_crush_connect import _grant_consent
from crush_lu.tests.test_verification_funnel_playwright import login

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


def test_mobile_coach_offers_and_member_confirms_in_french(
    page, browser, live_server, settings
):
    cache.clear()
    settings.DEBUG = True
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    url = live_server.url.replace("localhost", "crush.localhost")
    settings.CSRF_TRUSTED_ORIGINS = [url]
    coach = make_coach("camille")
    member = User.objects.create_user(
        username="lou", first_name="Lou", email="lou@example.com"
    )
    _grant_consent(coach.user)
    _grant_consent(member)
    profile = CrushProfile.objects.create(
        user=member,
        phone_verified=True,
        phone_number="+352621111111",
        location="Luxembourg",
        gender="M",
        preferred_language="fr",
        verification_status="pending",
    )
    output = Path("screenshots/verification-call-invites")
    output.mkdir(parents=True, exist_ok=True)
    mobile = {"width": 390, "height": 844}
    login(page.context, url, coach.user)
    page.set_viewport_size(mobile)
    page.emulate_media(reduced_motion="reduce")
    page.set_default_timeout(12000)
    page.goto(f"{url}/fr/coach/verify/")
    page.locator("#cookie-btn-decline").click()
    page.locator("[data-call-queue-link]").click()
    page.locator(
        f'[data-call-queue-actions="{profile.pk}"] [data-call-queue-claim]'
    ).click()
    panel = page.locator("#appointment")
    start = (timezone.localtime() + timedelta(days=2)).replace(hour=18, minute=0)
    for n in (1, 2):
        panel.locator(f'[name="start_{n}"]').fill(
            (start + timedelta(minutes=(n - 1) * 30)).strftime("%Y-%m-%dT%H:%M")
        )
    panel.get_by_role("heading").click()
    panel.evaluate("el => el.scrollIntoView({block: 'center'})")
    send = panel.locator('[value="offer"]')
    send.click(trial=True)
    panel.screenshot(path=str(output / "coach.png"))
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    send.click()
    expect(panel.locator('[data-call-invite-state="offered"]')).to_be_visible()
    context = browser.new_context(viewport=mobile, reduced_motion="reduce")
    try:
        login(context, url, member)
        candidate = context.new_page()
        candidate.set_default_timeout(12000)
        candidate.goto(f"{url}/fr/dashboard/")
        candidate.locator("#cookie-btn-decline").click()
        candidate.locator('[data-call-invite-state="offered"] a').click()
        offer = candidate.locator('[data-call-invite-state="offered"]')
        offer.locator('input[name="choice"][value="1"]').check()
        offer.screenshot(path=str(output / "member.png"))
        assert candidate.evaluate("document.documentElement.scrollWidth <= innerWidth")
        offer.locator('[value="book"]').click()
        confirmation = candidate.locator('[data-call-invite-state="booked"]')
        expect(confirmation).to_contain_text("18:30")
        confirmation.screenshot(path=str(output / "confirmed.png"))
        slot = ScreeningSlot.objects.get(status="booked", submission__profile=profile)
        assert slot.coach == coach
        page.goto(f"{url}/fr/coach/verify/")
        entry = page.locator("[data-verify-mine]")
        expect(entry).to_contain_text("18:30")
        entry.screenshot(path=str(output / "queue.png"))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        confirmation.locator("summary").click()
        confirmation.locator('[value="request"]').click()
        expect(
            candidate.locator('[data-call-invite-state="requested"]')
        ).to_be_visible()
        page.reload()
        expect(entry.locator('[data-call-invite-state="requested"]')).to_be_visible()
        slot.refresh_from_db()
        assert slot.status == "cancelled"
    finally:
        context.close()
