"""An assigned coach reviews the exact uploaded files, then offers a call."""

from datetime import date
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from PIL import Image
from playwright.sync_api import expect

from crush_lu import context_processors
from crush_lu.models import (
    CrushProfile,
    CrushSiteConfig,
    ProfilePhotoFraming,
    ProfileSubmission,
)
from crush_lu.tests.real_person_check_helpers import make_coach
from crush_lu.tests.test_crush_connect import _grant_consent
from crush_lu.tests.test_verification_funnel_playwright import login

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


@pytest.mark.browser_context_args(has_touch=True)
@pytest.mark.parametrize("language,width", [("en", 390), ("fr", 360), ("de", 320)])
def test_review_crop_flag_invite_then_verify(
    page, live_server, settings, tmp_path, monkeypatch, language, width
):
    cache.clear()
    url = live_server.url.replace("localhost", "crush.localhost")
    settings.DEBUG = True
    settings.SESSION_COOKIE_SECURE = settings.CSRF_COOKIE_SECURE = False
    settings.CSRF_TRUSTED_ORIGINS = [url]
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    config = CrushSiteConfig.get_config()
    config.whatsapp_enabled = True
    config.whatsapp_number = "352000000"
    config.save()
    monkeypatch.setattr(
        context_processors, "_site_config_cache", {"config": None, "expires": 0}
    )
    coach = make_coach("samplecoach")
    coach.hybrid_features_enabled = True
    coach.availability_windows = [
        {"day": day, "start": "10:00", "end": "11:00"}
        for day in (
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        )
    ]
    coach.save(update_fields=["hybrid_features_enabled", "availability_windows"])
    member = User.objects.create_user(
        username="examplemember", email="examplemember@example.com", first_name="Mia"
    )
    _grant_consent(coach.user)
    _grant_consent(member)
    notice = Mock()
    monkeypatch.setattr("crush_lu.services.photo_review.notify_photo_revision", notice)
    storage = FileSystemStorage(location=tmp_path / "media")
    profile = CrushProfile.objects.create(
        user=member,
        date_of_birth=date(1995, 5, 15),
        phone_number="+352621111111",
        phone_verified=True,
        location="Luxembourg",
        gender="F",
        preferred_language=language,
        verification_status="pending",
    )
    for field, color in zip(
        ("photo_1", "photo_2", "photo_3"), ("plum", "thistle", "teal")
    ):
        monkeypatch.setattr(CrushProfile._meta.get_field(field), "storage", storage)
        img = BytesIO()
        Image.new("RGB", (480, 640), color).save(img, format="PNG")
        key = storage.save(field + ".png", ContentFile(img.getvalue()))
        setattr(profile, field, key)
    profile.save(update_fields=["photo_1", "photo_2", "photo_3"])
    ProfileSubmission.objects.create(profile=profile, coach=coach, status="pending")
    login(page.context, url, coach.user)
    page.set_viewport_size(dict(width=width, height=844))
    page.set_default_timeout(6500)
    page.emulate_media(reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    workspace = f"{url}/{language}/coach/verify/{profile.pk}/"

    def capture(name, target=page):
        output = Path("screenshots/guided-verification")
        output.mkdir(parents=True, exist_ok=True)
        target.screenshot(path=str(output / f"{language}-{name}.png"))
        assert not errors, errors
        assert target.evaluate("document.documentElement.scrollWidth <= innerWidth")

    if language == "en":
        page.route("**/photo_1**", lambda route: route.abort())
    assert page.goto(workspace).status == 200
    page.locator("#cookie-btn-decline").click()
    expect(page.locator(".crush-whatsapp-btn")).to_have_count(0)
    photos = page.locator("#photos")
    expect(photos).to_be_visible()
    expect(page.locator("#schedule")).to_be_hidden()
    assert not page.locator(
        "[name=approve_photos], [data-workspace-approve-all]"
    ).count()
    first = photos.locator('[data-review-field="photo_1"]')
    if language == "en":
        expect(first.locator("[data-retry-photo]")).to_be_visible()
        expect(first.locator("[data-approve-photo]")).to_be_disabled()
        expect(first.locator("[data-flag-photo]")).to_be_disabled()
        page.unroute("**/photo_1**")
        first.locator("[data-retry-photo]").click()
    expect(first.locator("[data-approve-photo]")).to_be_enabled()
    page.wait_for_function(
        "Array.from(document.querySelectorAll('#photos img')).every(img => img.naturalWidth > 0)"
    )
    capture("start")
    photos.locator("button[data-field=photo_3][aria-pressed]").tap()
    expect(
        photos.locator("[data-review-field=photo_3] [data-flag-photo]")
    ).to_be_visible()
    photos.locator("button[data-field=photo_1][aria-pressed]").tap()
    first.locator("[data-edit-crop]").tap()
    first.locator("[data-crop-target]").tap(position={"x": 50, "y": 88})
    capture("crop")
    first.locator("[data-use-crop]").tap()
    approve = first.locator("[data-approve-photo]")
    expect(approve).to_be_visible()
    assert ProfilePhotoFraming.objects.filter(
        profile=profile, photo_key=profile.photo_1.name
    ).exists()
    approve.tap()
    approve_second = photos.locator("[data-review-field=photo_2] [data-approve-photo]")
    approve_second.tap()
    photos.locator("[data-review-field=photo_3] [data-flag-photo]").tap()
    mark = photos.locator("[data-confirm-flag]")
    expect(mark).to_be_disabled()
    photos.locator("#replacement-reason").select_option("group_photo")
    mark.tap()
    summary = photos.locator("[data-photo-summary]")
    expect(summary).to_be_visible()
    capture("summary")
    assert not profile.photo_review_states.exists()
    notice.assert_not_called()
    summary.locator("[data-field=photo_2] button").tap()
    approve_second.tap()
    summary.locator("button[type=submit]:visible").tap()
    expect(page).to_have_url(workspace + "#schedule")
    expect(photos).to_be_hidden()
    form = page.locator("#appointment")
    expect(form).to_be_visible()
    capture("schedule")
    notice.assert_called_once()
    profile.refresh_from_db()
    assert profile.is_photo_review_approved
    assert profile.get_photo_field_review_status("photo_3") == "needs_revision"
    assert not profile.get_public_photo("photo_3")

    # The pending member can reach the flagged upload from Crush ID without
    # having to find the replacement notification again.
    with page.context.browser.new_context(
        has_touch=True,
        reduced_motion="reduce",
        viewport={"width": width, "height": 680 if width == 320 else 780},
    ) as member_context:
        login(member_context, url, member)
        member_page = member_context.new_page()
        member_page.on("pageerror", lambda e: errors.append(str(e)))
        # The member previews use direct media URLs outside the live server's root.
        for preview in Path(storage.location).glob("*.png"):
            member_page.route(
                f"**/{preview.name}",
                lambda route, request, path=preview: route.fulfill(path=path),
            )
        member_page.goto(f"{url}/{language}/id/")
        member_page.locator("#cookie-btn-decline").tap()
        expect(member_page.locator(".crush-whatsapp-btn")).to_have_count(1)
        member_page.locator("[data-crush-id-profile]").tap()
        expect(member_page).to_have_url(f"{url}/{language}/id/profile/?section=photos")
        expect(member_page.locator(".crush-whatsapp-btn")).to_have_count(0)
        third = member_page.locator("#photo-card-3")
        third.locator(".photo-upload-btn").tap()
        menu = third.get_by_role("menu")
        expect(menu).to_be_visible()
        expect(menu).to_have_css("opacity", "1")
        third.evaluate(
            "el => el.scrollIntoView({block: 'center', behavior: 'instant'})"
        )
        expect(third.get_by_role("status")).to_be_in_viewport(ratio=1)
        capture("replace", member_page)

    times = form.locator("[data-time]")
    expect(times).to_have_count(6)
    for i in range(3):
        times.nth(i).tap()
    expect(times.nth(3)).to_be_disabled()
    times.nth(1).tap()
    expect(times.nth(3)).to_be_enabled()
    expect(form.locator("[name=start_2]")).to_have_value(
        times.nth(2).get_attribute("data-time")
    )
    form.locator("h3").click()
    form.locator("[value=offer]").tap()
    expect(form.locator('[data-call-invite-state="offered"]')).to_be_visible()
    expect(page.locator("[data-return-to-queue]")).to_have_attribute(
        "href", f"/{language}/coach/verify/"
    )
    capture("waiting")
    profile.refresh_from_db()
    assert profile.verification_status == "pending"
    page.locator("[data-log-call]").tap()
    expect(page.locator("#outcome-panel-log")).to_be_visible()
    page.locator("[data-tab=verify]").tap()
    page.locator("[name=how][value=call]").check()
    page.locator("[name=confirm]").check()
    capture("outcome")
    with patch(
        "crush_lu.views_coach_verify._run_post_verification_side_effects"
    ), patch("crush_lu.signals.sync_profile_to_outlook"):
        page.locator("[data-verify-submit]").tap()
        expect(page).to_have_url(f"{url}/{language}/coach/verify/")
    profile.refresh_from_db()
    assert profile.verification_status == "verified"
    assert profile.get_photo_field_review_status("photo_3") == "needs_revision"
    assert not profile.get_public_photo("photo_3")
    notice.assert_called_once()
    assert not errors, errors
