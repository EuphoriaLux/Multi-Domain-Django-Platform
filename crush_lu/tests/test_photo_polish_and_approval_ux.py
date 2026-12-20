"""Tests for silent pre-verification photo studio, image polish, and emotional approval UX."""

from datetime import date
from io import BytesIO
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import Client, TestCase
from django.utils import timezone
from PIL import Image

from crush_lu.models import (
    CrushProfile,
    Notification,
    ProfilePhotoFraming,
    ProfilePhotoReviewState,
    ProfilePhotoUpload,
    ProfileSubmission,
    PublishedProfilePhoto,
)
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services.photo_order import swap_photo_slots
from crush_lu.services.photo_polish import (
    approve_all_unflagged_photos,
    approve_and_make_main,
    polish_member_photo,
)
from crush_lu.tests.test_coach_photo_review import _make_coach

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]

User = get_user_model()


@pytest.fixture(autouse=True)
def _clean_cache_and_media(settings, tmp_path):
    cache.clear()
    settings.AZURE_ACCOUNT_NAME = ""
    settings.MEDIA_ROOT = str(tmp_path)


def _jpeg_bytes(width=120, height=80, color=(40, 120, 220)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _unverified_member(username="pending_cleo"):
    user = User.objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="test-password-123",
        first_name="Cleo",
        last_name="Test",
        is_active=True,
    )
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    profile = CrushProfile.objects.create(
        user=user,
        date_of_birth=date(1993, 5, 14),
        gender="F",
        location="Luxembourg",
        phone_number="+352621555111",
        phone_verified=True,
        verification_status="pending",
        is_approved=False,
        is_active=True,
        photo_review_status="pending",
    )
    profile.photo_1.save(
        "p1.jpg", ContentFile(_jpeg_bytes(120, 80, (120, 40, 180))), save=False
    )
    profile.photo_2.save(
        "p2.jpg", ContentFile(_jpeg_bytes(80, 120, (40, 160, 120))), save=False
    )
    profile.save()
    return profile


def test_unverified_photo_swap_and_approve_send_zero_emails():
    coach = _make_coach("studio_coach")
    profile = _unverified_member("silent_cleo")
    k1 = profile.photo_1.name
    k2 = profile.photo_2.name

    with TestCase.captureOnCommitCallbacks(execute=True):
        approve_and_make_main(coach, profile.pk, "photo_2", k2, k1)

    profile.refresh_from_db()
    assert profile.photo_1.name == k2
    assert profile.photo_2.name == k1
    assert profile.get_photo_field_review_status("photo_1") == "approved"
    assert len(mail.outbox) == 0
    assert not Notification.objects.filter(
        user=profile.user, notification_type="photo_order_changed"
    ).exists()


def test_polish_rotate_right_and_auto_enhance_preserve_state_and_rotate_focus():
    coach = _make_coach("polish_coach")
    profile = _unverified_member("polish_member")
    old_key = profile.photo_1.name
    ProfilePhotoReviewState.objects.create(
        profile=profile,
        photo_field="photo_1",
        photo_key=old_key,
        status="approved",
        reviewed_by=coach,
    )
    PublishedProfilePhoto.objects.create(
        profile=profile, photo_field="photo_1", photo_key=old_key
    )
    ProfilePhotoFraming.objects.create(
        profile=profile, photo_key=old_key, focus_x=30, focus_y=20, set_by=coach
    )
    uploads_before = ProfilePhotoUpload.objects.filter(profile=profile).count()

    with TestCase.captureOnCommitCallbacks(execute=True):
        res = polish_member_photo(coach, profile, "photo_1", old_key, "rotate_right")

    profile.refresh_from_db()
    rotated_key = res["photo_key"]
    assert rotated_key != old_key
    assert profile.photo_1.name == rotated_key
    # 120x80 rotated 90 deg right becomes 80x120
    with profile.photo_1.storage.open(rotated_key, "rb") as fh:
        with Image.open(fh) as im:
            assert im.size == (80, 120)
    # Focus (30, 20) rotated right -> (100 - 20, 30) = (80, 30)
    framing = ProfilePhotoFraming.objects.get(profile=profile, photo_key=rotated_key)
    assert (framing.focus_x, framing.focus_y) == (80, 30)
    assert ProfilePhotoReviewState.objects.filter(
        profile=profile, photo_field="photo_1", photo_key=rotated_key, status="approved"
    ).exists()
    assert PublishedProfilePhoto.objects.filter(
        profile=profile, photo_field="photo_1", photo_key=rotated_key
    ).exists()
    # Never consumes member upload quota
    assert ProfilePhotoUpload.objects.filter(profile=profile).count() == uploads_before

    # Auto-enhance keeps framing coordinates and updates key cleanly
    with TestCase.captureOnCommitCallbacks(execute=True):
        res2 = polish_member_photo(
            coach, profile, "photo_1", rotated_key, "auto_enhance"
        )
    enhanced_key = res2["photo_key"]
    framing2 = ProfilePhotoFraming.objects.get(profile=profile, photo_key=enhanced_key)
    assert (framing2.focus_x, framing2.focus_y) == (80, 30)


def test_verified_member_swap_still_notifies():
    coach = _make_coach("verified_swap_coach")
    profile = _unverified_member("already_verified")
    CrushProfile.objects.filter(pk=profile.pk).update(
        verification_status="verified", is_approved=True, approved_at=timezone.now()
    )
    profile.refresh_from_db()
    approve_all_unflagged_photos(coach, profile)
    profile.refresh_from_db()

    with TestCase.captureOnCommitCallbacks(execute=True):
        swap_photo_slots(
            coach,
            profile,
            "photo_2",
            "photo_1",
            profile.photo_2.name,
            profile.photo_1.name,
        )

    assert Notification.objects.filter(
        user=profile.user, notification_type="photo_order_changed"
    ).exists()
    assert len(mail.outbox) == 1


@pytest.mark.parametrize("legacy_fields", [{}, {"approve_photos": "yes"}])
def test_workspace_verify_leaves_photos_alone_and_sends_welcome(legacy_fields):
    coach = _make_coach("sophie_coach")
    coach.user.first_name = "Sophie"
    coach.user.save()
    profile = _unverified_member("happy_member")
    ProfileSubmission.objects.create(profile=profile, coach=coach, status="pending")
    from crush_lu.services.photo_review import submit_member_review

    submit_member_review(
        coach,
        profile.pk,
        [
            {
                "photo_field": "photo_1",
                "photo_key": profile.photo_1.name,
                "decision": "approved",
            }
        ],
    )

    client = Client()
    client.force_login(coach.user)
    with patch("crush_lu.signals.sync_profile_to_outlook"):
        with TestCase.captureOnCommitCallbacks(execute=True):
            resp = client.post(
                f"/en/coach/verify/{profile.pk}/outcome/",
                {
                    "action": "verify",
                    "how": "call",
                    "confirm": "yes",
                    **legacy_fields,
                    "photo_key": profile.photo_1.name,
                    "reason": "Lovely intro chat!",
                },
            )

    assert resp.status_code == 302
    profile.refresh_from_db()
    assert profile.verification_status == "verified"
    assert profile.get_photo_field_review_status("photo_1") == "approved"
    assert profile.get_photo_field_review_status("photo_2") == "pending"
    assert not profile.get_public_photo("photo_2")
    assert len(mail.outbox) == 1
    assert "Welcome to Crush.lu" in mail.outbox[0].subject
    html_body = mail.outbox[0].alternatives[0][0]
    assert "See How Your Profile Looks" in html_body
    assert "Coach Sophie" in html_body

    # Now log in as the newly verified member and inspect /dashboard/?welcome=verified
    member_client = Client()
    member_client.force_login(profile.user)
    dash = member_client.get("/en/dashboard/?welcome=verified")
    assert dash.status_code == 200
    body = dash.content.decode()
    assert "How your profile looks to the community" in body
    assert "Officially Verified on Crush.lu" in body

    # Dismissing hides the celebration banner on subsequent plain /dashboard/ visits
    dismiss = member_client.post("/en/dashboard/dismiss-welcome/")
    assert dismiss.status_code == 302
    dash_after = member_client.get("/en/dashboard/").content.decode()
    assert "How your profile looks to the community" not in dash_after


def test_photo_studio_json_mode_updates_in_place_without_session_messages():
    coach = _make_coach("ajax_coach")
    profile = _unverified_member("ajax_cleo")
    client = Client()
    client.force_login(coach.user)
    headers = {
        "HTTP_ACCEPT": "application/json",
        "HTTP_X_REQUESTED_WITH": "XMLHttpRequest",
    }

    # 1. Auto-enhance returns 200 JSON with fresh photo_key & cache-busted URL
    old_k1 = profile.photo_1.name
    r1 = client.post(
        f"/en/coach/member/{profile.user_id}/photos/polish/",
        {"photo_field": "photo_1", "photo_key": old_k1, "operation": "auto_enhance"},
        **headers,
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["success"] is True
    new_k1 = d1["main_key"]
    assert new_k1 != old_k1
    assert d1["slots_by_field"]["photo_1"]["photo_key"] == new_k1
    assert "?v=" in d1["slots_by_field"]["photo_1"]["url"]

    # 2. Approve all returns 200 JSON and flips pending_slot_count to 0
    r2 = client.post(
        f"/en/coach/member/{profile.user_id}/photos/approve/",
        {"mode": "all", "photo_1_key": new_k1, "photo_2_key": profile.photo_2.name},
        **headers,
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["success"] is True
    assert d2["pending_slot_count"] == 0
    assert d2["all_photos_approved"] is True

    # 3. Swap photo_2 -> photo_1 returns 200 JSON with swapped main_key & 0 emails
    k2 = d2["slots_by_field"]["photo_2"]["photo_key"]
    with TestCase.captureOnCommitCallbacks(execute=True):
        r3 = client.post(
            f"/en/coach/member/{profile.user_id}/photos/swap/",
            {
                "photo_field": "photo_2",
                "photo_key": k2,
                "target_field": "photo_1",
                "target_key": new_k1,
            },
            **headers,
        )
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["success"] is True
    assert d3["main_key"] == k2
    assert len(mail.outbox) == 0

    # 4. Zero stale Django session messages queued by JSON requests
    next_page = client.get(f"/en/coach/member/{profile.user_id}/photos/")
    msgs = list(next_page.context["messages"])
    assert msgs == []
