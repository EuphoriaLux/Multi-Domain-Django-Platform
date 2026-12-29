"""The same mobile preview is embedded in three different page layouts."""

import json
from datetime import date

import pytest
from django.core.cache import cache
from django.core.files.storage import FileSystemStorage
from django.test import Client
from django.utils import timezone
from playwright.sync_api import expect

from crush_lu.models import CrushProfile
from crush_lu.tests.test_coach_photo_review import _make_coach
from crush_lu.tests.test_photo_polish_and_approval_ux import _unverified_member

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize(
    "surface,language", [("framing", "en"), ("workspace", "de"), ("dashboard", "fr")]
)
def test_phone_preview(
    page, live_server, settings, tmp_path, monkeypatch, surface, language
):
    cache.clear()
    storage = FileSystemStorage(location=tmp_path / "media")
    for field in ("photo_1", "photo_2"):
        monkeypatch.setattr(CrushProfile._meta.get_field(field), "storage", storage)
    profile = _unverified_member()
    profile.date_of_birth = date(timezone.now().year - 39, 1, 1)
    profile.event_vibe = "quiet_corner"
    profile.bio = "Legacy coach-only biography"
    if surface == "dashboard":
        profile.verification_status = "verified"
        profile.is_approved = True
        viewer = profile.user
        path = "dashboard/?welcome=verified"
    else:
        viewer = _make_coach().user
        path = (
            f"coach/member/{profile.user_id}/photos/?from=verify"
            if surface == "framing"
            else f"coach/verify/{profile.pk}/"
        )
    profile.save()
    client = Client()
    client.force_login(viewer)
    origin = live_server.url.replace("localhost", "crush.localhost")
    cookie = settings.SESSION_COOKIE_NAME
    page.context.add_cookies(
        [
            {"name": cookie, "value": client.cookies[cookie].value, "url": origin},
            {
                "name": "cookie_consent",
                "value": json.dumps(
                    {"essential": True, "analytics": False, "marketing": False}
                ),
                "url": origin,
            },
        ]
    )
    page.emulate_media(color_scheme="dark", reduced_motion="reduce")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.goto(f"{origin}/{language}/{path}").ok
    preview = page.locator("[data-how-profile-looks]")
    expect(preview.locator(".event-identity")).to_be_visible()
    expect(preview).not_to_contain_text(profile.bio)
    slides = preview.locator("[data-profile-slide]")
    advance = preview.locator("[data-profile-next]")
    if surface == "framing":
        main = page.locator('[data-photo-studio-slot="photo_1"]')
        # A toolbar tap must submit only its own operation with the right file.
        tools = main.locator("[data-polish-op]")
        expect(tools).to_have_count(3)
        for tool in tools.all():
            fields = tool.evaluate(
                "button => Object.fromEntries(new FormData(button.form, button))"
            )
            assert fields["operation"] == tool.get_attribute("data-polish-op")
            assert fields["photo_field"] == "photo_1"
            assert fields["photo_key"] == profile.photo_1.name
        guides = main.locator("[data-toggle-guides]")
        guides.click()
        expect(guides).to_have_attribute("aria-pressed", "false")
        guides.click()
        expect(guides).to_have_attribute("aria-pressed", "true")
        page.locator('a[href="#profile-preview"]').click()
        expect(slides.first).to_be_in_viewport(ratio=0.99)
        assert slides.first.bounding_box()["y"] >= 48
    expect(advance).to_be_visible()
    expect(slides).to_have_count(2)
    # On the dashboard the preview sits inside a member card (STYLE.md 2c).
    inset = 32 if surface == "dashboard" else 16
    for width in (320, 430, 390):
        page.set_viewport_size({"width": width, "height": 844})
        photo = slides.first.bounding_box()
        assert photo["x"] == inset and photo["width"] == width - 2 * inset
        assert photo["height"] == pytest.approx(photo["width"] * 1.25, abs=1)
        assert preview.locator("h3").bounding_box()["x"] == inset
        assert preview.evaluate("el => el.scrollWidth <= el.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    advance.click()
    expect(advance).to_contain_text("2 / 2")
    assert slides.last.bounding_box()["x"] == inset
    advance.press("Enter")
    expect(advance).to_contain_text("1 / 2")

    if surface == "framing":
        # A keyboard adjustment must reach all main crops, but not the next photo.
        editor = page.locator('[data-photo-studio-slot="photo_1"] [role="group"]')
        editor.press("ArrowRight")
        for image in preview.locator('[data-profile-photo="photo_1"]').all():
            expect(image).to_have_css("object-position", "52% 25%")
        expect(slides.last).to_have_css("object-position", "50% 25%")
        second = page.locator('[data-photo-studio-slot="photo_2"] [role="group"]')
        second.press("ArrowDown")
        expect(slides.last).to_have_css("object-position", "50% 27%")
        expect(slides.first).to_have_css("object-position", "52% 25%")
