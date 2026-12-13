"""What a member can and cannot change about their own verification.

Verification review of 2026-12-13:

* H1: wizard step 1 saves gender and date of birth through its own endpoint,
  which skipped the lock both profile forms apply once a profile is
  approved. A verified member could post a new gender or birth date, or
  leave the date out and blank it.
* L21: a pending or verified member who edited a wizard step was put back
  among the "finish your profile" reminders.
* L20: a special invitation with "auto-approve" approved the profile on the
  member's next login from any state, a rejected one included.
* D1 (owner decision): a member a coach verified on a call may enter Crush
  Connect and the Mix. Connect Week still needs a coach to have seen them.
"""

import json
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from crush_lu.connect_phase import cycle_access_open
from crush_lu.email_helpers import get_users_needing_reminder
from crush_lu.models import CrushProfile, SpecialUserExperience
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services.crush_connect import filter_connect_identity_verified
from crush_lu.services.profile_verification import reject_door_verification
from crush_lu.signals import check_special_user_experience
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    SiteTestMixin,
)

User = get_user_model()

BORN = date(1990, 5, 4)


def _member(email, *, status="incomplete", **extra):
    user = User.objects.create_user(username=email, email=email, password="pw12345678")
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    if status == "verified":
        extra.setdefault("is_approved", True)
        extra.setdefault("approved_at", timezone.now() - timedelta(days=3))
        extra.setdefault("verification_method", "coach_event")
    extra.setdefault("date_of_birth", BORN)
    extra.setdefault("gender", "F")
    return CrushProfile.objects.create(user=user, verification_status=status, **extra)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class WizardStepOneLockTests(SiteTestMixin, TestCase):
    """H1: gender and date of birth are fixed once the profile is approved."""

    URL = "/api/profile/save-step1/"

    def setUp(self):
        # Rate limits are counted per user id, and ids repeat across tests.
        cache.clear()

    def _save(self, profile, **changes):
        body = {
            "phone_number": "",
            "date_of_birth": "2001-02-03",
            "gender": "M",
            "location": "",
            "event_languages": ["en"],
        }
        body.update(changes)
        body = {key: value for key, value in body.items() if value is not None}
        self.client.force_login(profile.user)
        response = self.client.post(
            self.URL, data=json.dumps(body), content_type="application/json"
        )
        profile.refresh_from_db()
        return response

    def test_a_verified_member_cannot_change_gender_or_date_of_birth(self):
        profile = _member("verified@example.com", status="verified")
        response = self._save(profile)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(profile.date_of_birth, BORN)
        self.assertEqual(profile.gender, "F")
        # The rest of the step is still saved.
        self.assertEqual(profile.event_languages, ["en"])

    def test_leaving_the_date_out_does_not_blank_it(self):
        profile = _member("blank@example.com", status="verified")
        for missing in (None, ""):
            with self.subTest(sent=missing):
                response = self._save(profile, date_of_birth=missing, gender=missing)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(profile.date_of_birth, BORN)
                self.assertEqual(profile.gender, "F")

    def test_an_under_18_date_cannot_be_posted_onto_a_verified_profile(self):
        profile = _member("younger@example.com", status="verified")
        minor = timezone.now().date() - timedelta(days=16 * 365)
        response = self._save(profile, date_of_birth=minor.isoformat())
        # Not an error: the stored date simply stays.
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(profile.date_of_birth, BORN)

    def test_the_edit_keeps_the_member_verified(self):
        profile = _member(
            "still@example.com", status="verified", completion_status="submitted"
        )
        self._save(profile)
        self.assertEqual(profile.verification_status, "verified")
        self.assertTrue(profile.is_approved)
        # L21: and out of the "finish your profile" reminders.
        self.assertEqual(profile.completion_status, "submitted")

    def test_a_member_who_is_not_approved_yet_can_still_correct_both(self):
        for status in ("incomplete", "pending"):
            with self.subTest(status=status):
                profile = _member(f"{status}@example.com", status=status)
                response = self._save(profile)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(profile.date_of_birth, date(2001, 2, 3))
                self.assertEqual(profile.gender, "M")

    def test_leaving_the_date_out_keeps_it_before_approval_too(self):
        """Every age check skips a missing date, so it must not go missing."""
        profile = _member("pending-blank@example.com", status="pending")
        response = self._save(profile, date_of_birth="")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(profile.date_of_birth, BORN)

    def test_a_value_that_was_never_set_can_still_be_filled_in(self):
        profile = _member(
            "gaps@example.com", status="verified", date_of_birth=None, gender=""
        )
        response = self._save(profile)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(profile.date_of_birth, date(2001, 2, 3))
        self.assertEqual(profile.gender, "M")

    def test_a_pending_member_s_edit_keeps_them_pending(self):
        profile = _member(
            "pending-edit@example.com", status="pending", completion_status="submitted"
        )
        self._save(profile)
        self.assertEqual(profile.verification_status, "pending")
        self.assertEqual(profile.completion_status, "submitted")

    def test_an_unfinished_profile_is_still_marked_as_being_filled_in(self):
        profile = _member("draft@example.com", completion_status="not_started")
        self._save(profile)
        self.assertEqual(profile.verification_status, "incomplete")
        self.assertEqual(profile.completion_status, "step1")


class FinishYourProfileReminderTests(TestCase):
    """L21: the reminders go to unfinished profiles only."""

    def _signed_up(self, email, hours_ago=30, **extra):
        profile = _member(email, **extra)
        when = timezone.now() - timedelta(hours=hours_ago)
        CrushProfile.objects.filter(pk=profile.pk).update(created_at=when)
        User.objects.filter(pk=profile.user_id).update(date_joined=when)
        return profile.user

    def test_an_unfinished_profile_is_reminded(self):
        user = self._signed_up("unfinished@example.com", completion_status="step1")
        self.assertIn(user, get_users_needing_reminder("24h"))

    def test_a_submitted_or_verified_member_is_not_even_with_an_old_marker(self):
        """Profiles whose step marker an edit reset before this fix."""
        for status in ("pending", "verified", "rejected"):
            with self.subTest(status=status):
                user = self._signed_up(
                    f"{status}@example.com", status=status, completion_status="step1"
                )
                self.assertNotIn(user, get_users_needing_reminder("24h"))


class SpecialInvitationTests(TestCase):
    """L20: an auto-approving invitation never lifts a rejection."""

    def setUp(self):
        cache.clear()

    def _login(self, status):
        profile = _member(f"vip-{status}@example.com", status=status)
        SpecialUserExperience.objects.create(
            first_name="Vi",
            last_name="P",
            linked_user=profile.user,
            is_active=True,
            auto_approve_profile=True,
        )
        request = RequestFactory().get("/en/accounts/login/", HTTP_HOST="crush.lu")
        request.session = SessionStore()
        check_special_user_experience(sender=User, request=request, user=profile.user)
        profile.refresh_from_db()
        return profile, request

    def test_a_pending_profile_is_approved_on_login(self):
        for status in ("incomplete", "pending"):
            with self.subTest(status=status):
                profile, request = self._login(status)
                self.assertTrue(request.session["special_experience_active"])
                self.assertEqual(profile.verification_status, "verified")
                self.assertTrue(profile.is_approved)
                self.assertEqual(profile.verification_method, "admin")
                self.assertIsNotNone(profile.approved_at)

    def test_a_rejected_profile_stays_rejected(self):
        profile, request = self._login("rejected")
        # The invitation itself still opens.
        self.assertTrue(request.session["special_experience_active"])
        self.assertEqual(profile.verification_status, "rejected")
        self.assertFalse(profile.is_approved)
        self.assertIsNone(profile.approved_at)

    def test_a_verified_profile_keeps_its_date_and_method(self):
        profile = _member("vip-verified@example.com", status="verified")
        approved_at = profile.approved_at
        SpecialUserExperience.objects.create(
            first_name="Vi",
            last_name="P",
            linked_user=profile.user,
            is_active=True,
            auto_approve_profile=True,
        )
        request = RequestFactory().get("/en/accounts/login/", HTTP_HOST="crush.lu")
        request.session = SessionStore()
        check_special_user_experience(sender=User, request=request, user=profile.user)
        profile.refresh_from_db()
        self.assertEqual(profile.approved_at, approved_at)
        self.assertEqual(profile.verification_method, "coach_event")

    def test_a_member_under_18_is_not_approved_by_an_invitation(self):
        minor = timezone.now().date() - timedelta(days=17 * 365)
        profile = _member(
            "vip-minor@example.com", status="pending", date_of_birth=minor
        )
        SpecialUserExperience.objects.create(
            first_name="Vi",
            last_name="P",
            linked_user=profile.user,
            is_active=True,
            auto_approve_profile=True,
        )
        request = RequestFactory().get("/en/accounts/login/", HTTP_HOST="crush.lu")
        request.session = SessionStore()
        check_special_user_experience(sender=User, request=request, user=profile.user)
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "pending")


@override_settings(
    CRUSH_CONNECT_CANDIDATE_OPEN=True,
    CRUSH_CONNECT_LAUNCHED=False,
    CONNECT_WEEK_HUMAN_VERIFICATION_REQUIRED=False,
    CONNECT_VIDEO_VERIFICATION_MODE="off",
)
class CoachCallOpensConnectTests(TestCase):
    """D1: a coach call opens Connect and the Mix, and not Connect Week."""

    def _in_queryset(self, profile):
        return filter_connect_identity_verified(
            User.objects.filter(pk=profile.user_id)
        ).exists()

    def _fresh(self, profile):
        return CrushProfile.objects.select_related("user").get(pk=profile.pk)

    def test_a_member_verified_on_a_call_may_enter_connect(self):
        profile = _member(
            "call@example.com", status="verified", verification_method="coach_call"
        )
        self.assertTrue(profile.is_coach_call_verified)
        self.assertTrue(profile.is_connect_identity_verified)
        # The page gate and the list gate give the same answer.
        self.assertTrue(self._in_queryset(profile))

    def test_but_not_connect_week_before_or_after_launch(self):
        profile = _member(
            "week@example.com", status="verified", verification_method="coach_call"
        )
        # Nobody saw them: the call is not coach-attested attendance.
        self.assertFalse(profile.has_attended_event)
        self.assertFalse(cycle_access_open(profile.user))
        with override_settings(CRUSH_CONNECT_LAUNCHED=True):
            self.assertFalse(cycle_access_open(self._fresh(profile).user))

    def test_other_remote_approvals_do_not_open_connect(self):
        for method in ("admin", "legacy", ""):
            with self.subTest(method=method):
                profile = _member(
                    f"m-{method or 'none'}@example.com",
                    status="verified",
                    verification_method=method,
                )
                self.assertFalse(profile.is_connect_identity_verified)
                self.assertFalse(self._in_queryset(profile))

    def test_the_call_stops_counting_once_the_verification_is_withdrawn(self):
        profile = _member(
            "gone@example.com", status="verified", verification_method="coach_call"
        )
        self.assertTrue(reject_door_verification(profile, target_status="rejected"))
        profile = self._fresh(profile)
        self.assertFalse(profile.is_coach_call_verified)
        self.assertFalse(profile.is_connect_identity_verified)
        self.assertFalse(self._in_queryset(profile))

    def test_a_pending_profile_with_a_stale_call_method_does_not_count(self):
        profile = _member(
            "stale@example.com", status="pending", verification_method="coach_call"
        )
        self.assertFalse(profile.is_connect_identity_verified)
        self.assertFalse(self._in_queryset(profile))
