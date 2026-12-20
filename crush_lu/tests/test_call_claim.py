"""Claim a member from the call queue, contact tools, coach after verifying."""

from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CallClaimTests(CoachUnverifiedBase):
    def _member(self, email="m@example.com", phone="+352621111111", **extra):
        return self._profile(email, phone_verified=True, phone_number=phone, **extra)

    def _claim(self, profile, user=None):
        self.client.force_login(user or self.coach_user)
        return self.client.post(
            reverse("crush_lu:coach_call_claim", kwargs={"profile_id": profile.pk})
        )

    def test_claim_creates_an_owned_submission_and_opens_the_toolbox(self):
        from crush_lu.models import ProfileSubmission

        profile = self._member()
        resp = self._claim(profile)
        self.assertEqual(resp.status_code, 302)
        submission = ProfileSubmission.objects.get(profile=profile)
        self.assertEqual(submission.coach, self.coach)
        self.assertEqual(submission.status, "pending")

        page = self.client.get(
            reverse("crush_lu:coach_call", kwargs={"profile_id": profile.pk})
        )
        self.assertEqual(page.context["claim"].kind, "mine")
        self.assertContains(page, "data-call-toolbox")
        self.assertContains(page, f"tel:{profile.phone_number}")

    def test_unclaimed_page_offers_the_claim_and_hides_the_tools(self):
        profile = self._member()
        self.client.force_login(self.coach_user)
        page = self.client.get(
            reverse("crush_lu:coach_call", kwargs={"profile_id": profile.pk})
        )
        self.assertEqual(page.context["claim"].kind, "free")
        self.assertContains(page, "data-call-claim-button")
        self.assertNotContains(page, "data-call-toolbox")

    def test_a_second_coach_cannot_take_a_claimed_member(self):
        from crush_lu.models import ProfileSubmission

        profile = self._member()
        self._claim(profile)
        self._claim(profile, user=self.other_coach_user)
        self.assertEqual(
            ProfileSubmission.objects.get(profile=profile).coach, self.coach
        )
        page = self.client.get(
            reverse("crush_lu:coach_call", kwargs={"profile_id": profile.pk})
        )
        self.assertEqual(page.context["claim"].kind, "taken")

    def test_a_quiet_claim_can_be_taken_over(self):
        from crush_lu.models import ProfileSubmission

        profile = self._member()
        self._claim(profile)
        ProfileSubmission.objects.filter(profile=profile).update(
            assigned_at=timezone.now() - timedelta(days=8)
        )
        self._claim(profile, user=self.other_coach_user)
        self.assertEqual(
            ProfileSubmission.objects.get(profile=profile).coach, self.other_coach
        )

    def test_premium_member_belongs_to_their_chosen_coach(self):
        from crush_lu.models import ProfileSubmission

        profile = self._member(assigned_coach=self.coach)
        with patch(
            "crush_lu.models.CrushProfile.has_active_premium",
            new_callable=lambda: property(lambda self: True),
        ):
            self._claim(profile, user=self.other_coach_user)
            self.assertFalse(ProfileSubmission.objects.filter(profile=profile).exists())
            self._claim(profile)
        self.assertEqual(
            ProfileSubmission.objects.get(profile=profile).coach, self.coach
        )

    def test_logging_attaches_to_the_claim_and_blocks_other_coaches(self):
        from crush_lu.models import CallAttempt

        profile = self._member()
        self._claim(profile)
        log = reverse(
            "crush_lu:coach_unverified_log_call", kwargs={"profile_id": profile.pk}
        )
        self.client.post(log, {"outcome": "sms_sent", "back": "call"})
        attempt = CallAttempt.objects.get()
        self.assertEqual(attempt.result, "sms_sent")
        self.assertEqual(attempt.submission.profile, profile)

        self.client.force_login(self.other_coach_user)
        self.client.post(log, {"outcome": "reached"})
        self.assertEqual(CallAttempt.objects.count(), 1)

    def test_queue_rows_show_who_is_on_each_member(self):
        mine = self._member("mine@example.com", "+352621111112", name="Mine")
        free = self._member("free@example.com", "+352621111113", name="Free")
        self._claim(mine)
        resp = self.client.get(
            reverse("crush_lu:coach_unverified_profiles") + "?signal=callable"
        )
        kinds = {p.pk: p.claim.kind for p in resp.context["profiles"]}
        self.assertEqual(kinds[mine.pk], "mine")
        self.assertEqual(kinds[free.pk], "free")
        self.assertContains(resp, "data-call-queue-claim")


@override_settings(**CRUSH_LU_URL_SETTINGS)
class VerifyingCoachBecomesTheCoachTests(CoachUnverifiedBase):
    def _verify(self, profile, user):
        self._approve_main(profile)
        self.client.force_login(user)
        with patch("crush_lu.views_coach._run_post_verification_side_effects"):
            return self.client.post(
                reverse(
                    "crush_lu:coach_verify_member", kwargs={"user_id": profile.user_id}
                ),
                {"confirm": "yes", "photo_key": profile.photo_1.name, "how": "call"},
            )

    def test_verifying_coach_is_assigned(self):
        profile = self._profile("v@example.com")
        self._verify(profile, self.coach_user)
        profile.refresh_from_db()
        self.assertEqual(profile.assigned_coach, self.coach)
        self.assertIsNotNone(profile.assigned_coach_at)

    def test_an_existing_coach_is_kept(self):
        profile = self._profile("k@example.com", assigned_coach=self.other_coach)
        self._verify(profile, self.coach_user)
        profile.refresh_from_db()
        self.assertEqual(profile.assigned_coach, self.other_coach)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CoachChangeRequestTests(CoachUnverifiedBase):
    def _url(self):
        return reverse("crush_lu:coach_change_request")

    def test_member_with_a_coach_can_ask_for_free(self):
        from crush_lu.models import CoachChangeRequest

        profile = self._profile(
            "c@example.com", status="verified", assigned_coach=self.coach
        )
        self.client.force_login(profile.user)
        self.assertEqual(self.client.get(self._url()).status_code, 200)
        resp = self.client.post(self._url(), {"reason": "language", "note": "FR"})
        self.assertEqual(resp.status_code, 302)
        change = CoachChangeRequest.objects.get()
        self.assertEqual(change.current_coach, self.coach)
        self.assertTrue(change.is_open)
        # One open request at a time.
        self.client.post(self._url(), {"reason": "other"})
        self.assertEqual(CoachChangeRequest.objects.count(), 1)
        self.assertContains(self.client.get(self._url()), "data-coach-change-open")

    def test_invalid_reason_is_refused(self):
        from crush_lu.models import CoachChangeRequest

        profile = self._profile(
            "r@example.com", status="verified", assigned_coach=self.coach
        )
        self.client.force_login(profile.user)
        resp = self.client.post(self._url(), {"reason": "nope"})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(CoachChangeRequest.objects.exists())

    def test_member_without_a_coach_is_sent_back(self):
        profile = self._profile("n@example.com", status="verified")
        self.client.force_login(profile.user)
        self.assertEqual(self.client.get(self._url()).status_code, 302)
