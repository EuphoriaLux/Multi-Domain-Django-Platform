"""Shared member preview in coach tools and the approval dashboard."""

import re
from datetime import date

import pytest
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.translation import override

from crush_lu.models import ProfilePhotoFraming
from crush_lu.tests.test_coach_photo_review import _make_candidate, _make_coach
from crush_lu.tests.test_event_identity_surfaces import _make_interest
from crush_lu.views_coach_photos import build_member_photo_slots

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]
SLIDE = re.compile(r"<img\b[^>]*\bdata-profile-slide\b[^>]*>")


def _preview(profile, *, coach_view):
    request = RequestFactory().get("/")
    request.user = _make_coach().user if coach_view else profile.user
    slots = build_member_photo_slots(profile) if coach_view else []
    with override("en"):
        return render_to_string(
            "crush_lu/partials/_how_profile_looks_card.html",
            {
                "request": request,
                "profile": profile,
                "member": profile.user,
                "coach_view": coach_view,
                "preview_slots": slots,
            },
        )


@pytest.mark.parametrize("coach_view", [True, False], ids=["coach", "dashboard"])
def test_connect_preview_uses_age_band_even_when_exact_age_is_enabled(coach_view):
    profile = _make_candidate(
        username="cleo", is_approved=not coach_view, has_luxid=False
    )
    profile.date_of_birth = date(timezone.now().year - 37, 1, 1)
    profile.show_exact_age = True

    text = " ".join(strip_tags(_preview(profile, coach_view=coach_view)).split())

    assert "Cleo" in text and profile.age_range in text
    assert f"Cleo, {profile.age}" not in text
    if coach_view:
        assert "Verified" not in text


@pytest.mark.parametrize("coach_view", [True, False], ids=["coach", "dashboard"])
@pytest.mark.parametrize("with_identity", [True, False], ids=["identity", "empty"])
def test_preview_only_shows_structured_event_identity(coach_view, with_identity):
    profile = _make_candidate(is_approved=not coach_view)
    profile.bio = "Retained legacy bio"
    profile.interests = "Retained legacy interests"
    if with_identity:
        profile.event_vibe = "quiet_corner"
        profile.interests_new.set(
            _make_interest(f"trail-{i}", f"Trail {i}", sort_order=i) for i in range(5)
        )

    html = _preview(profile, coach_view=coach_view)

    assert profile.bio not in html and profile.interests not in html
    if with_identity:
        assert "Quiet corner conversations" in html
        assert re.findall(r"Trail \d", html) == [f"Trail {i}" for i in range(4)]
    else:
        assert "event-identity" not in html


@pytest.mark.parametrize("slots", [(), (1,), (1, 3), (1, 2, 3)])
def test_coach_gallery_shows_only_occupied_slots_in_order(slots):
    profile = _make_candidate(has_photo=False, is_approved=False)
    for slot in slots:
        setattr(profile, f"photo_{slot}", f"users/1/photos/photo{slot}.jpg")

    html = _preview(profile, coach_view=True)

    assert "data-how-profile-looks" in html
    for slot, slide in zip(slots, SLIDE.findall(html), strict=True):
        assert f"/photo_{slot}/" in slide
    assert ("data-profile-next" in html) == (len(slots) > 1)
    if not slots:
        assert "<img" not in html


def test_dashboard_gallery_preserves_the_saved_focus_for_each_photo():
    profile = _make_candidate()
    profile.photo_3 = "users/1/photos/third.jpg"
    for photo, x in [(profile.photo_1, 0), (profile.photo_3, 70)]:
        ProfilePhotoFraming.objects.create(
            profile=profile, photo_key=photo.name, focus_x=x, focus_y=20
        )

    html = _preview(profile, coach_view=False)

    main, third = SLIDE.findall(html)
    assert 'style="object-position: 0% 20%"' in main
    assert 'style="object-position: 70% 20%"' in third
    assert "data-profile-next" in html
