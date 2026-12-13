"""Public badges and private Crush ID checks describe evidence independently of access."""

import re

import pytest
from allauth.socialaccount.models import SocialAccount
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import CrushCoach, CrushProfile, EventRegistration
from crush_lu.tests.real_person_check_helpers import (
    make_coach,
    make_member,
    profile_of,
    set_photo,
)
from crush_lu.tests.test_connect_video_admission import grant as grant_admission
from crush_lu.tests.test_crush_connect import _grant_consent, _login_eligible
from crush_lu.tests.test_event_lobby import _attend, _make_event
from crush_lu.tests.test_real_person_check_member_ui import grant
from crush_lu.tests.test_verify_on_checkin import _scan

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def coach():
    scanner = make_coach()
    _grant_consent(scanner.user)
    return scanner


def _ticket(user):
    return EventRegistration.objects.create(
        event=_make_event(), user=user, status="confirmed"
    )


@pytest.mark.parametrize("method", ["luxid", "coach_call"])
def test_remote_then_in_person_then_new_photo(method, coach, settings):
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = True
    settings.CONNECT_REAL_PERSON_BADGE_VISIBLE = True
    linked = method == "luxid"
    user = make_member("remote", has_luxid=linked)
    CrushProfile.objects.filter(user=user).update(verification_method=method)
    reg = _ticket(user)
    before = profile_of(user).public_verification
    assert before.kind == ("identity" if linked else "voice")

    assert _scan(reg, reg.event, coach).status_code == 200
    profile = profile_of(user)
    assert profile.verification_method == method
    assert profile.is_photo_verified
    badge = profile.public_verification
    assert badge.kind == "met"
    assert badge.luxid is linked

    set_photo(user, f"users/{user.pk}/photos/new.jpg")
    profile = profile_of(user)
    assert not profile.is_photo_verified
    assert profile.public_verification.kind == "met"


def test_manual_photo_check_before_attendance_is_not_gold(client, coach):
    user = make_member("manual", has_luxid=False)
    reg = _ticket(user)
    client.force_login(coach.user)
    resp = client.post(f"/api/events/{reg.event_id}/verify/{reg.pk}/")
    assert resp.status_code == 200
    reg.refresh_from_db()
    assert reg.status == "confirmed"
    assert profile_of(user).public_verification.kind == "in_person"
    _login_eligible(client, user)
    assert _checks(client.get("/en/id/")) == set()


def _checks(response):
    assert response.status_code == 200
    rows = re.findall(
        r'data-crush-id-check="(\w+)" data-complete="(true|false)"',
        response.content.decode(),
    )
    assert [key for key, _ in rows] == ["luxid", "voice", "video", "met"]
    return {key for key, value in rows if value == "true"}


def test_video_admission_never_claims_an_in_person_meeting(client, coach, settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = True
    settings.CONNECT_VIDEO_VERIFICATION_MODE = "public"
    settings.CONNECT_WEEK_HUMAN_VERIFICATION_REQUIRED = True
    user = make_member("cid_video_admission")
    CrushProfile.objects.filter(user=user).update(
        verification_method="luxid", approved_at=timezone.now(), phone_verified=True
    )
    grant_admission(user, coach)
    _login_eligible(client, user)
    response = client.get("/en/id/")
    assert response.context["level"] == 3
    assert _checks(response) == {"luxid", "video"}
    body = response.content.decode()
    assert "Verified in person" not in body
    assert "then a coach in person" not in body
    assert "Open video check" not in body
    assert "Browse events" in body


@pytest.mark.parametrize("medium", ["voice", "video"])
def test_private_call_uses_recorded_medium_even_with_new_photo_and_hidden_badges(
    client, settings, medium
):
    settings.CONNECT_REAL_PERSON_BADGE_VISIBLE = False
    user = make_member("cid_call", has_luxid=False)
    grant(user, medium)
    set_photo(user, f"users/{user.pk}/photos/new.jpg")
    _login_eligible(client, user)
    response = client.get("/en/id/")
    assert _checks(response) == {medium}
    assert response.context["public_badge"]["state"] == "hidden"
    CrushProfile.objects.filter(user=user).update(approved_at=timezone.now())
    assert _checks(client.get("/en/id/")) == set()


def test_crush_id_preserves_all_four_checks_and_tracks_undone_attendance(client, coach):
    user = make_member("cid_all")
    CrushProfile.objects.filter(user=user).update(verification_method="coach_call")
    grant(user, "video")
    _login_eligible(client, user)
    assert _checks(client.get("/en/id/")) == {"luxid", "voice", "video"}
    reg = _ticket(user)
    assert _scan(reg, reg.event, coach).status_code == 200
    set_photo(user, f"users/{user.pk}/photos/new.jpg")
    response = client.get("/en/id/")
    assert _checks(response) == {"luxid", "voice", "video", "met"}
    assert b'data-verification="met"' in response.content
    EventRegistration.objects.filter(pk=reg.pk).update(status="confirmed")
    assert _checks(client.get("/en/id/")) == {"luxid", "voice", "video"}


def test_crush_id_and_dashboard_show_combined_evidence_without_event_details(
    client, coach, settings
):
    settings.CONNECT_WEEK_HUMAN_VERIFICATION_REQUIRED = True
    user = make_member("combined")
    _login_eligible(client, user)
    before = client.get("/en/id/").content.decode()
    assert 'data-verification="identity"' in before
    assert "data-crush-id-badge-action" in before
    reg = _ticket(user)
    assert _scan(reg, reg.event, coach).status_code == 200
    set_photo(user, f"users/{user.pk}/photos/new.jpg")
    hub = client.get("/en/id/").content.decode()
    card = hub.split("data-crush-id-badge-preview", 1)[1].split("</section>", 1)[0]
    assert "gold badge stays" in card
    assert "also checked in person" not in card
    dashboard = render_to_string(
        "crush_lu/partials/_verification_journey.html", {"profile": profile_of(user)}
    )
    for markup in (card, dashboard):
        assert 'data-verification="met"' in markup
        assert ("Verified with LuxID" in markup) or ("Identity verified" in markup)
        assert reg.event.title not in markup
        assert coach.user.username not in markup


def test_only_the_last_qualifying_attendance_losing_its_evidence_removes_gold(coach):
    user = make_member("repeat")
    registrations = [_ticket(user), _ticket(user)]
    for registration in registrations:
        assert _scan(registration, registration.event, coach).status_code == 200
    for registration, expected in zip(registrations, ["met", "identity"]):
        EventRegistration.objects.filter(pk=registration.pk).update(
            checkin_scanned_by_coach=None, checkin_attested_photo_key=""
        )
        set_photo(user, f"users/{user.pk}/photos/new.jpg")
        assert profile_of(user).public_verification.kind == expected


def test_grant_and_self_scan_are_insufficient_but_legacy_photo_counts(coach):
    user = make_member("old", has_luxid=False)
    event = _make_event()
    event.coaches.add(coach)
    reg = _attend(user, event)
    reg.refresh_from_db()
    assert reg.checkin_granted_coach == coach
    assert profile_of(user).public_verification.kind != "met"

    rows = EventRegistration.objects.filter(pk=reg.pk)
    rows.update(checkin_scanned_by_coach=CrushCoach.objects.create(user=user))
    assert profile_of(user).public_verification.kind != "met"
    rows.update(checkin_scanned_by_coach=None, checkin_attested_photo_key="old.jpg")
    assert profile_of(user).public_verification.kind == "met"


@pytest.mark.parametrize("action", ["undo", "cancelled", "no_show", "cancel_event"])
def test_withdrawn_evidence_loses_gold(client, coach, action):
    user = make_member("attendee")
    reg = _ticket(user)
    assert _scan(reg, reg.event, coach).status_code == 200
    assert profile_of(user).public_verification.kind == "met"

    if action == "undo":
        client.force_login(coach.user)
        url = reverse("coach_undo_checkin", args=[reg.event_id, reg.pk])
        assert client.post(url).status_code in (200, 302)
    elif action == "cancel_event":
        reg.event.is_cancelled = True
        reg.event.save(update_fields=["is_cancelled"])
    else:
        EventRegistration.objects.filter(pk=reg.pk).update(status=action)
    assert profile_of(user).public_verification.kind != "met"


@pytest.mark.parametrize("disabled", ["profile", "account", "rejected", "flagged_fake"])
def test_inactive_or_rejected_members_show_no_evidence(coach, disabled):
    user = make_member("inactive")
    reg = _ticket(user)
    assert _scan(reg, reg.event, coach).status_code == 200
    if disabled == "account":
        user.is_active = False
        user.save(update_fields=["is_active"])
    elif disabled == "profile":
        CrushProfile.objects.filter(user=user).update(is_active=False)
    elif disabled == "flagged_fake":
        CrushProfile.objects.filter(user=user).update(
            photo_review_status="flagged_fake"
        )
    else:
        CrushProfile.objects.filter(user=user).update(
            verification_status="rejected", is_approved=False
        )
    badge = profile_of(user).public_verification
    assert badge.kind == ""
    assert not badge.luxid


def test_luxid_badge_requires_a_current_link():
    user = make_member("digital")
    CrushProfile.objects.filter(user=user).update(verification_method="luxid")
    assert profile_of(user).public_verification.kind == "identity"
    SocialAccount.objects.filter(user=user, provider="luxid").delete()
    badge = profile_of(user).public_verification
    assert badge.kind == ""
    assert not badge.luxid


@pytest.mark.parametrize("kind", ["video", "voice"])
def test_remote_badges_respect_both_visibility_flags(settings, kind):
    user = make_member("remotecheck", has_luxid=False)
    if kind == "video":
        grant(user, "video")
    else:
        CrushProfile.objects.filter(user=user).update(verification_method="coach_call")
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = True
    settings.CONNECT_REAL_PERSON_BADGE_VISIBLE = True
    assert profile_of(user).public_verification.kind == kind
    settings.CONNECT_REAL_PERSON_BADGE_VISIBLE = False
    assert profile_of(user).public_verification.kind == ""
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = False
    settings.CONNECT_REAL_PERSON_BADGE_VISIBLE = True
    assert profile_of(user).public_verification.kind == ""
