"""Platform-wide verification consistency (follow-up to PR #1460).

The four checks (LuxID, coach call, video, met in person) are evidence and
coexist. None of them changes access: profile approval, Connect Week,
candidate eligibility and Premium keep their own gates. These tests pin the
evidence matrix, the coach-facing overview, the door check-in row and the
dashboard wording, and that the access answers stay what they were.
"""

import pytest
from django.core.cache import cache
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from crush_lu.connect_phase import cycle_access_open
from crush_lu.models import CrushProfile, EventRegistration, ProfileSubmission
from crush_lu.services.public_verification import (
    met_in_person_evidence,
    verification_checks,
    verification_details,
)
from crush_lu.tests.real_person_check_helpers import (
    make_coach,
    make_member,
    profile_of,
    set_photo,
)
from crush_lu.tests.test_connect_video_admission import grant as grant_admission
from crush_lu.tests.test_crush_connect import _grant_consent, _login_eligible
from crush_lu.tests.test_event_lobby import _attend, _make_event
from crush_lu.tests.test_real_person_check_member_ui import grant as grant_badge
from crush_lu.tests.test_verify_on_checkin import _scan

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]

NONE = {"luxid": False, "voice": False, "video": False, "met": False}


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()


@pytest.fixture
def coach():
    scanner = make_coach("consistency_coach")
    _grant_consent(scanner.user)
    return scanner


def _checks(user):
    return verification_checks(profile_of(user))


def _expect(**true):
    return {**NONE, **true}


def _ticket(user, **event_kwargs):
    return EventRegistration.objects.create(
        event=_make_event(**event_kwargs), user=user, status="confirmed"
    )


def _met(user, coach):
    reg = _ticket(user)
    assert _scan(reg, reg.event, coach).status_code == 200
    return reg


def _access(user):
    """The access answers this PR must not move."""
    profile = profile_of(user)
    return (
        profile.is_approved,
        profile.has_attended_event,
        profile.is_connect_identity_verified,
        cycle_access_open(user),
    )


# ---------------------------------------------------------------------------
# Evidence matrix
# ---------------------------------------------------------------------------


def test_unverified_member_has_no_checks():
    user = make_member("cons_unverified", has_luxid=False, is_approved=False)
    CrushProfile.objects.filter(user=user).update(verification_status="pending")
    assert _checks(user) == NONE
    assert profile_of(user).public_verification.kind == ""


def test_phone_confirmed_only_is_not_a_coach_check(client):
    user = make_member("cons_phone", has_luxid=False, is_approved=False)
    CrushProfile.objects.filter(user=user).update(
        verification_status="pending", phone_verified=True
    )
    assert _checks(user) == NONE


def test_luxid_only():
    user = make_member("cons_luxid")
    CrushProfile.objects.filter(user=user).update(verification_method="luxid")
    assert _checks(user) == _expect(luxid=True)
    assert profile_of(user).public_verification.kind == "identity"


def test_coach_call_only_with_unknown_medium():
    user = make_member("cons_call", has_luxid=False)
    CrushProfile.objects.filter(user=user).update(verification_method="coach_call")
    assert _checks(user) == _expect(voice=True)
    row = {r["key"]: r for r in verification_details(profile_of(user))}["voice"]
    assert str(row["label"]) == "Coach verification call"
    assert str(row["detail"]) == "Call medium not recorded"


def test_historical_screening_call_counts_as_a_coach_call(coach):
    user = make_member("cons_screening", has_luxid=False)
    CrushProfile.objects.filter(user=user).update(verification_method="admin")
    ProfileSubmission.objects.create(
        profile=profile_of(user),
        coach=coach,
        status="approved",
        review_call_completed=True,
        review_call_date=timezone.now(),
    )
    assert _checks(user) == _expect(voice=True)
    row = {r["key"]: r for r in verification_details(profile_of(user))}["voice"]
    assert row["coach"] == coach.user.first_name


def test_phone_call_badge_records_the_medium(settings):
    user = make_member("cons_voice", has_luxid=False)
    grant_badge(user, "voice")
    row = {r["key"]: r for r in verification_details(profile_of(user))}["voice"]
    assert row["complete"]
    assert str(row["detail"]) == "By phone"


def test_video_badge_only_is_optional_and_not_connect_week():
    user = make_member("cons_video", has_luxid=False)
    grant_badge(user, "video")
    assert _checks(user) == _expect(video=True)
    row = {r["key"]: r for r in verification_details(profile_of(user))}["video"]
    assert not row["connect_week"]
    assert "does not open Connect Week" in str(row["detail"])


def test_luxid_plus_video_admission_opens_the_week_but_never_claims_met(settings):
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    settings.CRUSH_CONNECT_LAUNCHED = False
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = True
    settings.CONNECT_VIDEO_VERIFICATION_MODE = "public"
    settings.CONNECT_WEEK_HUMAN_VERIFICATION_REQUIRED = True
    user = make_member("cons_video_week")
    CrushProfile.objects.filter(user=user).update(approved_at=timezone.now())
    grant_admission(user, make_coach("cons_video_coach"))
    assert _checks(user) == _expect(luxid=True, video=True)
    row = {r["key"]: r for r in verification_details(profile_of(user))}["video"]
    assert row["connect_week"]
    assert profile_of(user).public_verification.kind != "met"


def test_physical_only(coach):
    user = make_member("cons_met", has_luxid=False)
    _met(user, coach)
    assert _checks(user) == _expect(met=True)


def test_luxid_plus_physical(coach):
    user = make_member("cons_met_luxid")
    _met(user, coach)
    assert _checks(user) == _expect(luxid=True, met=True)
    badge = profile_of(user).public_verification
    assert badge.kind == "met" and badge.luxid


def test_all_four(coach):
    user = make_member("cons_all")
    CrushProfile.objects.filter(user=user).update(verification_method="coach_call")
    grant_badge(user, "video")
    _met(user, coach)
    assert _checks(user) == _expect(luxid=True, voice=True, video=True, met=True)


def test_registration_without_attendance_is_not_gold():
    user = make_member("cons_booked", has_luxid=False)
    _ticket(user)
    assert not _checks(user)["met"]
    assert met_in_person_evidence(profile_of(user)) is None


def test_attendance_without_coach_evidence_keeps_access_but_not_gold(coach):
    user = make_member("cons_granted", has_luxid=False)
    event = _make_event()
    event.coaches.add(coach)
    _attend(user, event)
    profile = profile_of(user)
    assert profile.has_attended_event  # Connect Week gate: unchanged
    assert not _checks(user)["met"]


def test_cancelled_event_is_not_gold(coach):
    user = make_member("cons_cancelled", has_luxid=False)
    reg = _met(user, coach)
    reg.event.is_cancelled = True
    reg.event.save(update_fields=["is_cancelled"])
    assert not _checks(user)["met"]


def test_changed_primary_photo_keeps_gold_but_not_the_photo_check(coach):
    user = make_member("cons_photo", has_luxid=False)
    _met(user, coach)
    assert profile_of(user).is_photo_verified
    set_photo(user, f"users/{user.pk}/photos/new.jpg")
    profile = profile_of(user)
    assert verification_checks(profile)["met"]
    assert not profile.is_photo_verified


def test_revoked_verification_removes_every_check(coach):
    user = make_member("cons_revoked")
    CrushProfile.objects.filter(user=user).update(verification_method="coach_call")
    _met(user, coach)
    CrushProfile.objects.filter(user=user).update(
        verification_status="rejected", is_approved=False
    )
    assert _checks(user) == NONE


def test_legacy_coach_event_method_alone_is_access_not_gold():
    user = make_member("cons_legacy", has_luxid=False)
    CrushProfile.objects.filter(user=user).update(verification_method="coach_event")
    profile = profile_of(user)
    assert profile.has_attended_event  # grandfathered Connect Week route
    assert not verification_checks(profile)["met"]


def test_disabled_badge_flags_hide_the_public_badge_not_the_private_check(settings):
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = False
    settings.CONNECT_REAL_PERSON_BADGE_VISIBLE = False
    user = make_member("cons_flags", has_luxid=False)
    CrushProfile.objects.filter(user=user).update(verification_method="coach_call")
    assert profile_of(user).public_verification.kind == ""
    assert _checks(user)["voice"]


@pytest.mark.parametrize("premium", [False, True])
def test_access_answers_do_not_depend_on_evidence_presentation(coach, premium):
    user = make_member(f"cons_access_{premium}", premium=premium)
    before = _access(user)
    verification_details(profile_of(user))
    verification_checks(profile_of(user))
    assert _access(user) == before


# ---------------------------------------------------------------------------
# Door check-in row
# ---------------------------------------------------------------------------


def test_coach_scan_returns_gold_at_once_and_undo_takes_it_back(client, coach):
    user = make_member("cons_door")
    reg = _ticket(user)
    row = _scan(reg, reg.event, coach).json()["row"]
    assert row["met_in_person"] is True
    assert row["luxid"] is True
    assert row["photo_verified"] is True

    client.force_login(coach.user)
    undo = client.post(reverse("coach_undo_checkin", args=[reg.event_id, reg.pk]))
    assert undo.status_code == 200
    assert undo.json()["row"]["met_in_person"] is False


def test_self_scan_payload_carries_no_trust_facts():
    user = make_member("cons_self")
    reg = _ticket(user)
    payload = _scan(reg, reg.event).json()
    row = payload.get("row") or {}
    assert "met_in_person" not in row
    assert "met_in_person" not in str(payload)
    assert "luxid" not in row


def test_door_page_labels_approval_and_trust_separately(client, coach):
    approved = make_member("cons_door_luxid")
    reg = _ticket(approved)
    client.force_login(coach.user)
    body = client.get(f"/en/coach/events/{reg.event_id}/checkin/").content.decode()
    assert "Profile approved" in body
    assert 'data-trust-pill="luxid"' in body
    assert 'data-trust-pill="met"' not in body


# ---------------------------------------------------------------------------
# Coach overview and member surfaces
# ---------------------------------------------------------------------------


def test_coach_member_overview_shows_the_compact_overview(client, coach):
    user = make_member("cons_overview")
    reg = _met(user, coach)
    client.force_login(coach.user)
    body = client.get(f"/en/coach/member/{user.pk}/").content.decode()
    assert "data-verification-overview" in body
    assert 'data-overview-check="met" data-complete="true"' in body
    assert 'data-overview-check="voice" data-complete="false"' in body
    assert reg.event.title in body  # coaches may see where
    assert "No badge</" not in body


def test_dashboard_names_the_coach_who_met_you_only_with_evidence(client, coach):
    from crush_lu.views import _build_dashboard_verifier

    user = make_member("cons_dash", has_luxid=False)
    CrushProfile.objects.filter(user=user).update(verification_method="coach_event")
    profile = profile_of(user)
    assert _build_dashboard_verifier(profile, coach, False) is None
    card = _build_dashboard_verifier(profile, coach, False, met_coach=coach)
    assert str(card["subtitle"]) == "The coach who met you"


def test_dashboard_bar_links_to_crush_id_and_offers_events_without_gold():
    user = make_member("cons_bar")
    html = render_to_string(
        "crush_lu/partials/_verification_journey.html", {"profile": profile_of(user)}
    )
    assert "data-crush-id-link" in html
    assert "data-gold-badge-nudge" in html
    assert 'data-verification-badge="luxid"' in html


def test_dashboard_bar_drops_the_events_nudge_once_gold(coach):
    user = make_member("cons_bar_gold")
    _met(user, coach)
    html = render_to_string(
        "crush_lu/partials/_verification_journey.html", {"profile": profile_of(user)}
    )
    assert 'data-verification="met"' in html
    assert "data-gold-badge-nudge" not in html
    assert coach.user.username not in html


def test_crush_id_labels_the_call_and_explains_privacy(client):
    user = make_member("cons_cid", has_luxid=False)
    CrushProfile.objects.filter(user=user).update(verification_method="coach_call")
    _login_eligible(client, user)
    body = client.get("/en/id/").content.decode()
    assert "Coach verification call" in body
    assert "Phone call with a coach" not in body
    assert "data-crush-id-badge-privacy" in body


@pytest.mark.parametrize("lang", ["en", "fr", "de"])
def test_premium_page_no_longer_promises_everyone_was_met(client, lang):
    body = client.get(f"/{lang}/premium/").content.decode()
    assert "Everyone your coach introduces you to has been met the same way" not in (
        body
    )
    assert "people who were verified in person" not in body
