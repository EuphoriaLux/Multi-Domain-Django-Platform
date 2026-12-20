"""One French verification appointment in independent coach and member sessions."""

from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone
from playwright.sync_api import expect

from crush_lu.models import CrushProfile, EmailPreference, ScreeningSlot
from crush_lu.tests.real_person_check_helpers import make_coach
from crush_lu.tests.test_coach_whatsapp_followup import POST, _graph_ok
from crush_lu.tests.test_crush_connect import _grant_consent
from crush_lu.tests.test_verification_funnel_playwright import login

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


def test_mobile_coach_offers_and_member_confirms_in_french(
    page, browser, live_server, settings, monkeypatch
):
    cache.clear()
    settings.DEBUG = True
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.META_WHATSAPP_ACCESS_TOKEN = "test-token"
    settings.META_WHATSAPP_APP_SECRET = "test-secret"
    settings.META_WABA_ID = "test-waba"
    settings.META_PHONE_NUMBER_ID = "1000"
    settings.WHATSAPP_COACH_WELCOME_TEMPLATE = "crush_coach_welcome"
    settings.WHATSAPP_COACH_DIRECT_SEND = False
    post = Mock(return_value=_graph_ok())
    monkeypatch.setattr(POST, post)
    url = live_server.url.replace("localhost", "crush.localhost")
    settings.CSRF_TRUSTED_ORIGINS = [url]
    coach = make_coach("camille")
    coach.user.first_name = "Camille"
    coach.user.save(update_fields=["first_name"])
    coach.whatsapp_phone_number_id = "2000"
    coach.save(update_fields=["whatsapp_phone_number_id"])
    member = User.objects.create_user(
        username="lou", first_name="Lou", email="lou@example.com"
    )
    _grant_consent(coach.user)
    _grant_consent(member)
    prefs = EmailPreference.get_or_create_for_user(member)
    prefs.whatsapp_opt_in = True
    prefs.save(update_fields=["whatsapp_opt_in"])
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
    workspace = f"{url}/fr/coach/verify/{profile.pk}/#appointment"
    language = panel.locator("#invite-language")
    expect(language).to_have_value("fr")
    post.assert_not_called()
    language.select_option("de")
    expect(panel.locator("[data-whatsapp-preview=de]")).to_contain_text("Camille")
    expect(panel.locator("[data-whatsapp-preview=de]")).to_be_visible()
    expect(panel.locator("[data-whatsapp-preview=fr]")).to_be_hidden()
    panel.locator("#invite-whatsapp").uncheck()
    expect(language).to_be_hidden()
    panel.locator("#invite-whatsapp").check()
    language.select_option("fr")
    expect(panel.locator("[data-whatsapp-preview=fr]")).to_be_visible()
    expect(panel.locator("[data-whatsapp-preview=de]")).to_be_hidden()
    start = (timezone.localtime() + timedelta(days=2)).replace(hour=18, minute=0)
    first = panel.locator('[name="start_1"]')
    second = panel.locator('[name="start_2"]')
    expect(second).to_be_hidden()
    first.fill(start.strftime("%Y-%m-%dT%H:%M"))
    panel.locator("[data-add-call-times] summary").click()
    second.fill((start + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"))
    language.select_option("de")
    panel.locator("#invite-whatsapp").uncheck()
    panel.locator('[value="offer"]').click()
    expect(page).to_have_url(workspace)
    expect(panel.locator("[data-invite-error]")).to_be_visible()
    expect(first).to_have_value(start.strftime("%Y-%m-%dT%H:%M"))
    expect(second).to_be_visible()
    expect(second).to_have_value(
        (start + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    )
    expect(panel.locator("#invite-whatsapp")).not_to_be_checked()
    post.assert_not_called()
    panel.locator("#invite-whatsapp").check()
    expect(language).to_have_value("de")
    language.select_option("fr")
    second.fill((start + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M"))
    panel.get_by_role("heading").click()
    panel.evaluate("el => el.scrollIntoView({block: 'center'})")
    send = panel.locator('[value="offer"]')
    send.click(trial=True)
    # Capture the whole form between the fixed bars, at the same mobile width.
    page.set_viewport_size({**mobile, "height": 1320})
    panel.evaluate("el => el.scrollIntoView({block: 'center'})")
    panel.screenshot(path=str(output / "coach.png"))
    page.set_viewport_size(mobile)
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth")
    send.click()
    expect(panel.locator('[data-call-invite-state="offered"]')).to_be_visible()
    expect(page).to_have_url(workspace)
    expect(panel.locator("[data-welcome-receipt]")).to_contain_text("Français")
    post.assert_called_once()
    assert post.call_args.kwargs["json"]["template"]["language"]["code"] == "fr"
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
