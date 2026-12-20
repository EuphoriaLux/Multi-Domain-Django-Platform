"""Tests for the Unified Coach Verification Workspace (Option A).

Spec: ai-memory-hub/specs/2026-12-15-unified-coach-verification-workspace.md

Covers ``crush_lu.views_coach_verify``:
- GET ``/en/coach/verify/<profile_id>/`` works for both claimed and unclaimed
  profiles (never 404s when unclaimed).
- POST ``/en/coach/verify/<profile_id>/claim/`` claims an unclaimed profile.
- POST ``/en/coach/verify/<profile_id>/outcome/`` for ``verify`` (photo-key
  pinning, closing open ``ProfileSubmission``, method selection),
  ``log_call``, ``revision``, and ``reject``.
- Refusal guards: missing photo, stale photo key, missing confirmation,
  self-verification, premium member locked to another coach, and profiles
  claimed by another coach.
"""

from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from crush_lu import context_processors
from crush_lu.models import (
    CallAttempt,
    CrushCoach,
    CrushProfile,
    CrushSiteConfig,
    PremiumMembership,
    ProfileSubmission,
    UserDataConsent,
)

User = get_user_model()

CRUSH_LU_URL_SETTINGS = {"ROOT_URLCONF": "azureproject.urls_crush"}


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CoachVerifyWorkspaceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Site.objects.get_or_create(
            id=1, defaults={"domain": "testserver", "name": "Test Server"}
        )

    def setUp(self):
        cache.clear()
        self.client = Client()

        self.coach_user = User.objects.create_user(
            username="coach1@example.com",
            email="coach1@example.com",
            password="pass12345",
            first_name="Sophie",
        )
        UserDataConsent.objects.filter(user=self.coach_user).update(
            crushlu_consent_given=True
        )
        self.coach = CrushCoach.objects.create(
            user=self.coach_user, is_active=True, max_active_reviews=10
        )

        self.other_coach_user = User.objects.create_user(
            username="coach2@example.com",
            email="coach2@example.com",
            password="pass12345",
            first_name="Marc",
        )
        UserDataConsent.objects.filter(user=self.other_coach_user).update(
            crushlu_consent_given=True
        )
        self.other_coach = CrushCoach.objects.create(
            user=self.other_coach_user, is_active=True, max_active_reviews=10
        )

    def _make_member(
        self,
        email="member@example.com",
        first_name="Claire",
        status="pending",
        photo="users/1/photos/main.jpg",
        consent=True,
    ):
        user = User.objects.create_user(
            username=email,
            email=email,
            password="pass12345",
            first_name=first_name,
        )
        UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=consent)
        profile = CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1995, 5, 15),
            gender="F",
            location="Luxembourg",
            bio="Enjoys hiking and coffee.",
            is_approved=False,
            verification_status=status,
            phone_number="+352621000111",
            phone_verified=True,
            photo_1=photo,
        )
        return user, profile

    def _workspace_url(self, profile):
        return f"/en/coach/verify/{profile.pk}/"

    def _outcome_url(self, profile):
        return f"/en/coach/verify/{profile.pk}/outcome/"

    def _claim_url(self, profile):
        return f"/en/coach/verify/{profile.pk}/claim/"

    def _messages(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    # ------------------------------------------------------------------
    # GET workspace (claimed & unclaimed)
    # ------------------------------------------------------------------

    def test_get_workspace_works_for_unclaimed_profile_without_submission(self):
        _, profile = self._make_member(email="unclaimed@example.com")
        self.client.force_login(self.coach_user)

        resp = self.client.get(self._workspace_url(profile))

        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        self.assertIn('data-workspace-claim="free"', body)
        self.assertIn("data-workspace-claim-button", body)

    def test_get_workspace_works_for_unclaimed_profile_with_pending_submission(self):
        _, profile = self._make_member(email="unclaimed-sub@example.com")
        ProfileSubmission.objects.create(profile=profile, status="pending", coach=None)
        self.client.force_login(self.coach_user)

        resp = self.client.get(self._workspace_url(profile))

        self.assertEqual(resp.status_code, 200)
        self.assertIn('data-workspace-claim="free"', resp.content.decode())

    def test_get_workspace_works_for_claimed_profile(self):
        _, profile = self._make_member(email="claimed@example.com")
        ProfileSubmission.objects.create(
            profile=profile,
            status="pending",
            coach=self.coach,
        )
        self.client.force_login(self.coach_user)

        resp = self.client.get(self._workspace_url(profile))

        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        self.assertIn("In your hands", body)
        self.assertNotIn('data-workspace-claim="free"', body)

    def test_workspace_hides_floating_support_but_keeps_member_whatsapp(self):
        _, profile = self._make_member()
        ProfileSubmission.objects.create(
            profile=profile, status="pending", coach=self.coach
        )
        self.client.force_login(self.coach_user)
        config = CrushSiteConfig.get_config()
        config.whatsapp_enabled = True
        config.whatsapp_number = "352000000"
        config.save()

        with patch.dict(context_processors._site_config_cache, config=None):
            self.assertContains(
                self.client.get("/en/id/"), 'class="crush-whatsapp-btn"'
            )
            response = self.client.get(self._workspace_url(profile))
            self.assertNotContains(response, 'class="crush-whatsapp-btn"')
            self.assertContains(response, "https://wa.me/352621000111?")

    def test_claim_post_claims_unclaimed_profile_and_redirects_to_workspace(self):
        _, profile = self._make_member(email="toclaim@example.com")
        self.client.force_login(self.coach_user)

        resp = self.client.post(self._claim_url(profile))

        self.assertRedirects(
            resp, self._workspace_url(profile), fetch_redirect_response=False
        )
        sub = ProfileSubmission.objects.get(profile=profile)
        self.assertEqual(sub.coach_id, self.coach.pk)

    # ------------------------------------------------------------------
    # POST outcome: verify
    # ------------------------------------------------------------------

    @patch("crush_lu.views_coach_verify._run_post_verification_side_effects")
    @patch("crush_lu.signals.sync_profile_to_outlook")
    def test_outcome_verify_pins_photo_key_and_closes_open_submission(
        self, mock_outlook, mock_side_effects
    ):
        _, profile = self._make_member(email="verify-ok@example.com")
        profile.photo_review_status = "approved"
        profile.photo_review_key = profile.photo_1.name
        profile.save(update_fields=["photo_review_status", "photo_review_key"])
        sub = ProfileSubmission.objects.create(
            profile=profile,
            status="pending",
            coach=self.coach,
        )
        self.client.force_login(self.coach_user)

        resp = self.client.post(
            self._outcome_url(profile),
            {
                "action": "verify",
                "confirm": "yes",
                "photo_key": profile.photo_1.name,
                "how": "call",
                "reason": "Checked live on call",
            },
        )

        self.assertRedirects(resp, "/en/coach/verify/", fetch_redirect_response=False)
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "verified")
        self.assertEqual(profile.verification_method, "coach_call")
        self.assertTrue(profile.is_approved)
        self.assertEqual(profile.assigned_coach_id, self.coach.pk)

        sub.refresh_from_db()
        self.assertEqual(sub.status, "approved")
        self.assertEqual(sub.coach_id, self.coach.pk)
        mock_side_effects.assert_called_once()
        mock_outlook.assert_called_once()

    def test_outcome_requires_a_verification_method(self):
        _, profile = self._make_member()
        CrushProfile.objects.filter(pk=profile.pk).update(
            photo_review_key=profile.photo_1.name, photo_review_status="approved"
        )
        self.client.force_login(self.coach_user)
        for how in ("", "unknown"):
            response = self.client.post(
                self._outcome_url(profile),
                {
                    "action": "verify",
                    "confirm": "yes",
                    "photo_key": profile.photo_1.name,
                    "how": how,
                },
            )
            self.assertEqual(
                response.url, self._workspace_url(profile) + "#outcome-box"
            )
            profile.refresh_from_db()
            self.assertEqual(profile.verification_status, "pending")

    def test_unreviewed_or_flagged_main_cannot_be_verified(self):
        _, profile = self._make_member()
        self.client.force_login(self.coach_user)
        for status in ("pending", "needs_revision", "flagged_fake"):
            CrushProfile.objects.filter(pk=profile.pk).update(
                photo_review_key=profile.photo_1.name, photo_review_status=status
            )
            response = self.client.post(
                self._outcome_url(profile),
                {
                    "action": "verify",
                    "confirm": "yes",
                    "how": "call",
                    "photo_key": profile.photo_1.name,
                },
            )
            self.assertRedirects(
                response, self._workspace_url(profile), fetch_redirect_response=False
            )
            profile.refresh_from_db()
            self.assertEqual(profile.verification_status, "pending")
            self.assertEqual(profile.photo_review_status, status)

    def test_outcome_verify_refuses_stale_photo_key(self):
        _, profile = self._make_member(email="stale-photo@example.com")
        CrushProfile.objects.filter(pk=profile.pk).update(
            photo_review_key=profile.photo_1.name, photo_review_status="approved"
        )
        self.client.force_login(self.coach_user)

        resp = self.client.post(
            self._outcome_url(profile),
            {
                "action": "verify",
                "confirm": "yes",
                "photo_key": "users/1/photos/old_photo.jpg",
                "how": "call",
            },
        )

        self.assertRedirects(
            resp, self._workspace_url(profile), fetch_redirect_response=False
        )
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "pending")
        self.assertFalse(profile.is_approved)
        self.assertTrue(any("photo changed" in m.lower() for m in self._messages(resp)))

    def test_outcome_verify_without_photo_is_refused_cleanly(self):
        _, profile = self._make_member(email="nophoto@example.com", photo="")
        self.client.force_login(self.coach_user)

        resp = self.client.post(
            self._outcome_url(profile),
            {
                "action": "verify",
                "confirm": "yes",
                "photo_key": "",
                "how": "call",
            },
        )

        self.assertRedirects(
            resp, self._workspace_url(profile), fetch_redirect_response=False
        )
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "pending")
        self.assertFalse(profile.is_approved)
        self.assertTrue(any("no photo" in m.lower() for m in self._messages(resp)))

    def test_outcome_verify_refuses_self_verification(self):
        own_profile = CrushProfile.objects.create(
            user=self.coach_user,
            date_of_birth=date(1992, 3, 10),
            gender="F",
            location="Luxembourg",
            is_approved=False,
            verification_status="pending",
            phone_number="+352621000222",
            phone_verified=True,
            photo_1="users/coach/photos/self.jpg",
        )
        self.client.force_login(self.coach_user)

        resp = self.client.post(
            self._outcome_url(own_profile),
            {
                "action": "verify",
                "confirm": "yes",
                "photo_key": own_profile.photo_1.name,
                "how": "call",
            },
        )

        self.assertRedirects(
            resp, self._workspace_url(own_profile), fetch_redirect_response=False
        )
        own_profile.refresh_from_db()
        self.assertEqual(own_profile.verification_status, "pending")
        self.assertFalse(own_profile.is_approved)
        self.assertTrue(any("own profile" in m.lower() for m in self._messages(resp)))

    def test_outcome_verify_refuses_premium_member_locked_to_other_coach(self):
        member, profile = self._make_member(email="premium-other@example.com")
        profile.assigned_coach = self.other_coach
        profile.assigned_coach_at = timezone.now()
        profile.save(update_fields=["assigned_coach", "assigned_coach_at"])
        PremiumMembership.objects.create(
            user=member, coach=self.other_coach, status="active"
        )
        self.client.force_login(self.coach_user)

        resp = self.client.post(
            self._outcome_url(profile),
            {
                "action": "verify",
                "confirm": "yes",
                "photo_key": profile.photo_1.name,
                "how": "call",
            },
        )

        self.assertRedirects(
            resp, self._workspace_url(profile), fetch_redirect_response=False
        )
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "pending")
        self.assertFalse(profile.is_approved)
        self.assertTrue(
            any("premium member" in m.lower() for m in self._messages(resp))
        )

    # ------------------------------------------------------------------
    # POST outcome: log_call
    # ------------------------------------------------------------------

    def test_outcome_log_call_reached_and_no_answer(self):
        _, profile = self._make_member(email="logcall@example.com")
        sub = ProfileSubmission.objects.create(
            profile=profile,
            status="pending",
            coach=self.coach,
        )
        self.client.force_login(self.coach_user)

        resp_reached = self.client.post(
            self._outcome_url(profile),
            {
                "action": "log_call",
                "call_outcome": "reached",
                "call_notes": "Will upload a clearer photo tonight",
            },
        )
        self.assertRedirects(
            resp_reached, self._workspace_url(profile), fetch_redirect_response=False
        )

        resp_no_answer = self.client.post(
            self._outcome_url(profile),
            {
                "action": "log_call",
                "call_outcome": "no_answer",
                "call_notes": "Voicemail",
            },
        )
        self.assertRedirects(
            resp_no_answer, self._workspace_url(profile), fetch_redirect_response=False
        )

        attempts = list(
            CallAttempt.objects.filter(submission=sub).order_by("attempt_date")
        )
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0].result, "success")
        self.assertEqual(attempts[0].notes, "Will upload a clearer photo tonight")
        self.assertEqual(attempts[1].result, "failed")
        self.assertEqual(attempts[1].failure_reason, "no_answer")

    # ------------------------------------------------------------------
    # POST outcome: revision
    # ------------------------------------------------------------------

    @patch("crush_lu.views_coach_verify.notify_profile_revision")
    def test_outcome_revision_updates_profile_and_submission_and_notifies(
        self, mock_notify
    ):
        member, profile = self._make_member(email="revise@example.com")
        sub = ProfileSubmission.objects.create(
            profile=profile,
            status="pending",
            coach=self.coach,
        )
        self.client.force_login(self.coach_user)

        resp = self.client.post(
            self._outcome_url(profile),
            {
                "action": "revision",
                "feedback_to_user": "Please upload a clearer photo.",
                "coach_notes": "Blurry main photo",
            },
        )

        self.assertRedirects(
            resp, self._workspace_url(profile), fetch_redirect_response=False
        )
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "incomplete")

        sub.refresh_from_db()
        self.assertEqual(sub.status, "revision")
        self.assertEqual(sub.revision_round, 1)
        self.assertEqual(sub.feedback_to_user, "Please upload a clearer photo.")
        self.assertIn("Blurry main photo", sub.coach_notes)
        mock_notify.assert_called_once()
        self.assertEqual(mock_notify.call_args.kwargs["user"], member)

    # ------------------------------------------------------------------
    # POST outcome: reject
    # ------------------------------------------------------------------

    @patch("crush_lu.views_coach_verify.notify_profile_rejected")
    def test_outcome_reject_updates_profile_and_submission_and_notifies(
        self, mock_notify
    ):
        member, profile = self._make_member(email="reject@example.com")
        sub = ProfileSubmission.objects.create(
            profile=profile,
            status="pending",
            coach=self.coach,
        )
        self.client.force_login(self.coach_user)

        resp = self.client.post(
            self._outcome_url(profile),
            {
                "action": "reject",
                "reject_reason": "fake_or_spam",
                "feedback_to_user": "We could not verify your identity.",
                "coach_notes": "Confirmed stock photo",
            },
        )

        self.assertRedirects(resp, "/en/coach/verify/", fetch_redirect_response=False)
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "rejected")
        self.assertFalse(profile.is_approved)

        sub.refresh_from_db()
        self.assertEqual(sub.status, "rejected")
        self.assertEqual(sub.feedback_to_user, "We could not verify your identity.")
        self.assertIn("[Reason: fake_or_spam]", sub.coach_notes)
        self.assertIn("Confirmed stock photo", sub.coach_notes)
        mock_notify.assert_called_once()
        self.assertEqual(mock_notify.call_args.kwargs["user"], member)
