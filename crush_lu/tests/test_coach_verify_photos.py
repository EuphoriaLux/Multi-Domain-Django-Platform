"""The guided coach review pins decisions to the files shown on screen."""

from datetime import date
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache

from crush_lu.models import (
    CrushProfile,
    ProfilePhotoReviewLog,
    ProfilePhotoReviewState,
    ProfileSubmission,
    PublishedProfilePhoto,
    UserDataConsent,
)
from crush_lu.tests.test_coach_photo_review import _make_coach

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def member(client):
    cache.clear()
    coach = _make_coach()
    client.force_login(coach.user)
    user = get_user_model().objects.create_user(
        username="review_member", email="review_member@example.com"
    )
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    profile = CrushProfile.objects.create(
        user=user,
        date_of_birth=date(1995, 1, 1),
        gender="F",
        location="Luxembourg",
        phone_number="+352621555111",
        phone_verified=True,
        verification_status="pending",
        photo_1="photos/main.jpg",
        photo_2="photos/extra.jpg",
    )
    ProfileSubmission.objects.create(profile=profile, coach=coach, status="pending")
    return profile


def _decisions(member):
    return {
        "photo_1_key": member.photo_1.name,
        "photo_1_decision": "approved",
        "photo_2_key": member.photo_2.name,
        "photo_2_decision": "needs_revision",
        "photo_2_reason": "group_photo",
    }


def test_approved_main_and_two_replacements_send_one_notice(
    member, client, django_capture_on_commit_callbacks
):
    member.photo_3 = "photos/third.jpg"
    member.save(update_fields=["photo_3"])
    data = _decisions(member)
    data.update(
        photo_3_key=member.photo_3.name,
        photo_3_decision="needs_revision",
        photo_3_reason="poor_lighting",
    )
    workspace = f"/en/coach/verify/{member.pk}/"
    with patch("crush_lu.services.photo_review.notify_photo_revision") as notify:
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(f"{workspace}photos/", data)
            notify.assert_not_called()
        notify.assert_called_once()
        assert notify.call_args.kwargs["photos"] == [
            {"photo_field": "photo_2", "reason": "group_photo"},
            {"photo_field": "photo_3", "reason": "poor_lighting"},
        ]
    assert response.url == f"{workspace}#schedule"
    member.refresh_from_db()
    assert member.verification_status == "pending"
    assert member.is_photo_review_approved
    assert member.get_photo_field_review_status("photo_2") == "needs_revision"
    assert member.get_photo_field_review_status("photo_3") == "needs_revision"
    assert (
        PublishedProfilePhoto.objects.get(profile=member).photo_key
        == member.photo_1.name
    )
    # A second tap must not repeat the decisions.
    assert client.post(f"{workspace}photos/", data).url == f"{workspace}#photos"
    assert ProfilePhotoReviewLog.objects.filter(profile=member).count() == 3


def test_main_photo_replacement_keeps_coach_on_photos(member, client):
    data = _decisions(member)
    data.update(
        photo_1_decision="needs_revision",
        photo_1_reason="unclear_face",
        photo_2_decision="approved",
    )
    workspace = f"/en/coach/verify/{member.pk}/"
    assert client.post(f"{workspace}photos/", data).url == f"{workspace}#photos"
    member.refresh_from_db()
    assert member.get_photo_field_review_status("photo_1") == "needs_revision"
    assert member.get_photo_field_review_status("photo_2") == "approved"


@pytest.mark.parametrize(
    "changes",
    [
        {"photo_2_key": "photos/previous.jpg"},
        {"photo_2_key": "", "photo_2_decision": ""},
        {"photo_2_decision": ""},
        {"photo_2_reason": ""},
        {"photo_2_reason": "fake_profile", "photo_2_decision": "flagged_fake"},
        {"photo_3_key": "photos/deleted.jpg", "photo_3_decision": "approved"},
    ],
)
def test_incomplete_or_stale_review_saves_nothing(member, client, changes):
    workspace = f"/en/coach/verify/{member.pk}/"
    response = client.post(f"{workspace}photos/", _decisions(member) | changes)
    assert response.url == f"{workspace}#photos"
    assert not ProfilePhotoReviewState.objects.filter(profile=member).exists()
    assert not PublishedProfilePhoto.objects.filter(profile=member).exists()


def test_only_current_owner_can_review(member, client):
    client.force_login(_make_coach("another_coach").user)
    workspace = f"/en/coach/verify/{member.pk}/"
    response = client.post(f"{workspace}photos/", _decisions(member))
    assert response.url == f"{workspace}#photos"
    assert not ProfilePhotoReviewLog.objects.filter(profile=member).exists()


def test_bulk_studio_approval_cannot_publish_new_upload(member, client):
    data = {
        "mode": "all",
        "photo_1_key": member.photo_1.name,
        "photo_2_key": member.photo_2.name,
    }
    CrushProfile.objects.filter(pk=member.pk).update(photo_2="photos/new.jpg")
    response = client.post(
        f"/en/coach/member/{member.user_id}/photos/approve/",
        data,
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 409
    assert not PublishedProfilePhoto.objects.filter(profile=member).exists()
