"""The event badge stays readable alongside the independent photo check."""

from pathlib import Path

import pytest
from django.core.cache import cache
from django.core.signing import Signer
from playwright.sync_api import expect

from crush_lu.models import EventRegistration
from crush_lu.tests.real_person_check_helpers import make_coach, make_member, set_photo
from crush_lu.tests.test_crush_connect import _grant_consent
from crush_lu.tests.test_event_lobby import _make_event
from crush_lu.tests.test_verification_funnel_playwright import login

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


def test_badges_before_and_after_the_door_scan(page, live_server, settings):
    cache.clear()
    settings.DEBUG = True
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.AZURE_ACCOUNT_NAME = ""
    url = live_server.url.replace("localhost", "crush.localhost")
    settings.CSRF_TRUSTED_ORIGINS = [url]
    coach = make_coach()
    _grant_consent(coach.user)
    member = make_member("sophie", gender="F")
    registration = EventRegistration.objects.create(
        event=_make_event(), user=member, status="confirmed"
    )
    login(page.context, url, coach.user)
    page.set_viewport_size({"width": 375, "height": 960})
    page.emulate_media(reduced_motion="reduce")
    page.set_default_timeout(10000)
    # Use a neutral portrait placeholder for this synthetic account.
    page.route(
        "**/media/profile/**",
        lambda route: route.fulfill(
            content_type="image/svg+xml",
            body=(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 400">'
                '<rect width="320" height="400" fill="#8064ac"/>'
                '<circle cx="160" cy="158" r="63" fill="#efe9ff"/>'
                '<circle cx="160" cy="367" r="127" fill="#efe9ff"/></svg>'
            ),
        ),
    )
    output = Path("screenshots/met-in-person")
    output.mkdir(parents=True, exist_ok=True)
    path = f"/dev/connect-card/{member.pk}/"
    page.goto(f"{url}/fr{path}")
    page.locator("#cookie-btn-decline").click()
    card = page.locator("article[data-photo-viewer-group]")
    expect(card.locator('[data-verification="identity"]')).to_be_visible()
    expect(card.locator('[data-verification="met"]')).to_have_count(0)
    token = Signer().sign(f"{registration.pk}:{registration.event_id}")
    csrf = next(
        c["value"]
        for c in page.context.cookies()
        if c["name"] == settings.CSRF_COOKIE_NAME
    )
    status = page.evaluate(
        """async ([path, csrf]) => (await fetch(path, {
            method: 'POST', headers: {'X-CSRFToken': csrf}
        })).status""",
        [f"/api/events/checkin/{registration.pk}/{token}/", csrf],
    )
    assert status == 200
    for language, label in (
        ("fr", "Rencontre en personne"),
        ("de", "Persönlich getroffen"),
        ("en", "Met in person"),
    ):
        page.goto(f"{url}/{language}{path}")
        gold = card.locator('[data-verification="met"]')
        expect(gold).to_have_text(label)
        expect(card.locator("[data-met-detail]")).to_contain_text("LuxID")
        photo = card.locator("div.absolute.left-3 > span")
        expect(photo).to_be_visible()
        assert (
            gold.bounding_box()["y"] + gold.bounding_box()["height"]
            <= photo.bounding_box()["y"]
        )
        assert card.evaluate("el => el.scrollWidth <= el.clientWidth")
        card.evaluate("el => el.scrollIntoView({block: 'center'})")
        card.screenshot(path=str(output / f"{language}.png"))
    set_photo(member, f"users/{member.pk}/photos/new.jpg")
    page.reload()
    expect(card.locator('[data-verification="met"]')).to_be_visible()
    expect(card.locator("[data-met-detail]")).not_to_contain_text(
        "Main photo checked in person"
    )
