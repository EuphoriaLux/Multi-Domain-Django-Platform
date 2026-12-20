"""Dates proposed by the coach who took a member from the call queue."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import (
    ProfilePhotoReviewState,
    ProfileSubmission,
    ScreeningSlot,
    VerificationCallInvite,
)
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class VerificationCallInviteTests(CoachUnverifiedBase):
    def setUp(self):
        super().setUp()
        self.member = self._profile(
            "member@example.com", phone_verified=True, phone_number="+352621111111"
        )
        self.main_decision = ProfilePhotoReviewState.objects.create(
            profile=self.member,
            photo_field="photo_1",
            photo_key=self.member.photo_1.name,
            status="approved",
            reviewed_by=self.coach,
        )
        self.claim_url = reverse("crush_lu:coach_call_claim", args=[self.member.pk])
        self.coach_url = reverse("crush_lu:coach_call_invite", args=[self.member.pk])
        self.member_url = reverse("crush_lu:verification_call_invite")
        self.client.force_login(self.coach_user)
        self.client.post(self.claim_url)
        self.submission = ProfileSubmission.objects.get(profile=self.member)
        self.start = (timezone.localtime() + timedelta(days=2)).replace(
            hour=18, minute=0, second=0, microsecond=0
        )

    def _offer(self, *starts, revision=""):
        data = {"action": "offer", "revision": str(revision)}
        for i, start in enumerate(starts or [self.start], 1):
            data[f"start_{i}"] = start.strftime("%Y-%m-%dT%H:%M")
        return self.client.post(self.coach_url, data)

    def _invite(self):
        return VerificationCallInvite.objects.get(submission=self.submission)

    def _reply(self, revision, action="book", choice=0):
        self.client.post(
            self.member_url,
            {"action": action, "revision": str(revision), "choice": choice},
        )

    def _guided_offer(self, **overrides):
        return self.client.post(
            self.coach_url,
            {
                "guided_verification": "1",
                "action": "offer",
                "start_1": self.start.strftime("%Y-%m-%dT%H:%M"),
                **overrides,
            },
        )

    def test_legacy_offer_without_workspace_flag_still_requires_photo_review(self):
        call = reverse("crush_lu:coach_call", args=[self.member.pk])
        photos = (
            reverse("crush_lu:coach_verify_workspace", args=[self.member.pk])
            + "#photos"
        )
        self.assertContains(self.client.get(call), 'name="start_1"')
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            photo_1="uploads/replacement.jpg"
        )
        page = self.client.get(call)
        self.assertContains(page, f'href="{photos}"')
        self.assertNotContains(page, 'name="start_1"')
        self.assertEqual(self._offer().url, photos)
        self.assertFalse(VerificationCallInvite.objects.exists())
        self.main_decision.photo_key = "uploads/replacement.jpg"
        self.main_decision.save(update_fields=["photo_key"])
        self.assertEqual(self._offer().url, call)
        self.assertEqual(self._invite().status, "offered")

    def test_workspace_rechecks_current_uploads_and_allows_flagged_secondary(self):
        workspace = reverse("crush_lu:coach_verify_workspace", args=[self.member.pk])
        self.main_decision.delete()
        self.assertEqual(self._guided_offer().url, workspace + "#photos")
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            photo_review_status="approved",
            photo_review_key=self.member.photo_1.name,
            photo_2="uploads/new.jpg",
        )
        decision = ProfilePhotoReviewState.objects.create(
            profile=self.member,
            photo_field="photo_2",
            photo_key="uploads/replaced.jpg",
            status="approved",
        )
        self.assertEqual(self._guided_offer().url, workspace + "#photos")
        self.assertFalse(VerificationCallInvite.objects.exists())
        decision.photo_key = "uploads/new.jpg"
        decision.status = "needs_revision"
        decision.save()
        self.assertEqual(self._guided_offer().url, workspace + "#appointment")
        self.assertEqual(self._invite().status, "offered")

    def test_workspace_retry_keeps_times_once_and_stays_with_this_member(self):
        workspace = reverse("crush_lu:coach_verify_workspace", args=[self.member.pk])
        self.CrushProfile.objects.filter(pk=self.member.pk).update(photo_1="")
        first = self.start.strftime("%Y-%m-%dT%H:%M")
        second = (self.start + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
        error = self._guided_offer(start_2=second)
        self.assertEqual(error.url, workspace + "#appointment")
        self.assertFalse(VerificationCallInvite.objects.exists())
        page = self.client.get(workspace)
        self.assertContains(page, 'name="guided_verification" value="1"')
        self.assertContains(page, "data-invite-error")
        self.assertContains(page, f'value="{first}"')
        self.assertContains(page, f'value="{second}"')
        self.assertFalse(page.context["invite_draft"]["send_whatsapp"])
        self.assertNotContains(self.client.get(workspace), f'value="{second}"')
        self.assertEqual(self._guided_offer().url, workspace + "#appointment")
        self.assertEqual(self._invite().status, "offered")

    def test_workspace_preserves_existing_invite_controls_after_photo_change(self):
        workspace = reverse("crush_lu:coach_verify_workspace", args=[self.member.pk])
        self._offer()
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            photo_1="uploads/new.jpg"
        )
        old_revision = str(self._invite().revision)
        response = self._guided_offer(revision=old_revision)
        self.assertEqual(response.url, workspace + "#appointment")
        invite = self._invite()
        self.assertNotEqual(str(invite.revision), old_revision)
        response = self.client.post(
            self.coach_url,
            {
                "guided_verification": "1",
                "action": "cancel",
                "revision": str(invite.revision),
            },
        )
        self.assertEqual(response.url, workspace + "#appointment")
        self.assertEqual(self._invite().status, "cancelled")
        response = self._guided_offer(revision=str(self._invite().revision))
        self.assertEqual(response.url, workspace + "#photos")

    def test_member_selects_a_date_with_the_same_coach_without_being_verified(self):
        later = self.start + timedelta(hours=1)
        self._offer(later, self.start, later + timedelta(days=1))
        invite = self._invite()
        self.assertEqual(invite.status, "offered")
        self.assertEqual(invite.coach, self.coach)
        self.assertEqual(invite.starts, [self.start, later, later + timedelta(days=1)])
        self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())
        for url in (
            reverse("crush_lu:coach_verify_hub"),
            reverse("crush_lu:coach_call", args=[self.member.pk]),
        ):
            self.assertContains(
                self.client.get(url), 'data-call-invite-state="offered"'
            )

        self.client.force_login(self.member.user)
        dashboard = reverse("crush_lu:dashboard")
        self.assertContains(
            self.client.get(dashboard), 'data-call-invite-state="offered"'
        )
        self.assertContains(
            self.client.get("/fr/id/verify/"), 'data-call-invite-state="offered"'
        )
        self.assertContains(self.client.get(self.member_url), str(invite.revision))
        self._reply(invite.revision, choice=1)
        self._reply(invite.revision, choice=0)  # double tap from an old page
        booked = self._invite()
        self.assertEqual(booked.status, "booked")
        self.assertNotEqual(booked.revision, invite.revision)
        slot = ScreeningSlot.objects.get(status="booked")
        self.assertEqual(slot, booked.slot)
        self.assertEqual(slot.submission, self.submission)
        self.assertEqual(slot.coach, self.coach)
        self.assertEqual(slot.start_at, later)
        self.assertEqual(slot.end_at, later + timedelta(minutes=15))
        self.assertContains(
            self.client.get(dashboard), 'data-call-invite-state="booked"'
        )
        self.submission.refresh_from_db()
        self.member.refresh_from_db()
        self.assertFalse(self.submission.review_call_completed)
        self.assertEqual(self.submission.status, "pending")
        self.assertEqual(self.member.verification_status, "pending")

    def test_only_the_claiming_coach_can_offer_or_cancel(self):
        self.client.force_login(self.other_coach_user)
        self._offer()
        self.assertFalse(VerificationCallInvite.objects.exists())
        self.client.force_login(self.coach_user)
        self._offer()
        invite = self._invite()
        self.client.force_login(self.other_coach_user)
        self.client.post(
            self.coach_url, {"action": "cancel", "revision": str(invite.revision)}
        )
        self.assertEqual(self._invite().status, "offered")

    def test_revision_is_not_authority_to_act_for_another_member(self):
        self._offer()
        invite = self._invite()
        self.client.logout()
        self._reply(invite.revision)
        self.client.force_login(self._profile("other@example.com").user)
        self.assertNotIn(
            str(invite.revision).encode(), self.client.get(self.member_url).content
        )
        self._reply(invite.revision)
        self._reply(invite.revision, action="request")
        self.assertEqual(self._invite().status, "offered")
        self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())

    def test_rejects_past_distant_and_overlapping_dates(self):
        for starts in (
            [self.start - timedelta(days=3)],
            [self.start + timedelta(days=30)],
            [self.start, self.start + timedelta(minutes=10)],
        ):
            with self.subTest(starts=starts):
                self._offer(*starts)
                self.assertFalse(VerificationCallInvite.objects.exists())

    def test_a_replacement_invalidates_both_old_forms(self):
        self._offer()
        before = self._invite()
        later = self.start + timedelta(days=1)
        self._offer(later, revision=before.revision)
        updated = self._invite()
        self.assertNotEqual(updated.revision, before.revision)
        self._offer(self.start, revision=before.revision)
        self.client.force_login(self.member.user)
        self._reply(before.revision)
        self._reply(updated.revision, choice=-1)
        self._reply(updated.revision, choice=1)
        self.assertEqual(self._invite().starts, [later])
        self.assertEqual(self._invite().status, "offered")
        self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())

    def test_overlap_with_another_call_is_checked_again_at_confirmation(self):
        self._offer()
        other = ScreeningSlot.objects.create(
            coach=self.coach,
            start_at=self.start - timedelta(minutes=10),
            end_at=self.start + timedelta(minutes=5),
            status="booked",
        )
        self.client.force_login(self.member.user)
        self._reply(self._invite().revision)
        self.assertEqual(ScreeningSlot.objects.get(status="booked"), other)
        self.assertNotEqual(self._invite().status, "booked")

    def test_member_can_request_other_dates_before_and_after_booking(self):
        self._offer()
        self.client.force_login(self.member.user)
        self._reply(self._invite().revision, action="request")
        requested = self._invite()
        self.assertEqual(requested.status, "requested")
        self.client.force_login(self.coach_user)
        self._offer(self.start + timedelta(days=1), revision=requested.revision)
        self.client.force_login(self.member.user)
        self._reply(self._invite().revision)
        booked = self._invite()
        self._reply(booked.revision, action="request")
        self.assertEqual(self._invite().status, "requested")
        booked.slot.refresh_from_db()
        self.assertEqual(booked.slot.status, "cancelled")

    def test_booked_call_keeps_its_owner_beyond_a_week_and_coach_can_cancel(self):
        self._offer(self.start + timedelta(days=10))
        self.client.force_login(self.member.user)
        self._reply(self._invite().revision)
        booked = self._invite()
        with patch(
            "django.utils.timezone.now", return_value=timezone.now() + timedelta(days=8)
        ):
            self.client.force_login(self.other_coach_user)
            self.client.post(self.claim_url)
            self.submission.refresh_from_db()
            self.assertEqual(self.submission.coach, self.coach)
            self.client.force_login(self.coach_user)
            self.client.post(
                self.coach_url, {"action": "cancel", "revision": str(booked.revision)}
            )
        self.assertEqual(self._invite().status, "cancelled")
        booked.slot.refresh_from_db()
        self.assertEqual(booked.slot.status, "cancelled")

    def test_cannot_book_a_time_that_has_passed(self):
        self._offer()
        self.client.force_login(self.member.user)
        with patch(
            "django.utils.timezone.now", return_value=self.start + timedelta(minutes=1)
        ):
            self._reply(self._invite().revision)
        self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())

    def test_generic_booking_cannot_supersede_the_agreed_coach(self):
        from crush_lu.api_admin_hybrid import _sweep_candidates

        token = uuid4()
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(
            booking_token=token,
            fallback_offered_at=timezone.now(),
            sla_deadline=timezone.now() - timedelta(days=1),
        )
        self._offer()
        self.submission.refresh_from_db()
        self.assertIsNone(self.submission.booking_token)
        self.assertFalse(
            _sweep_candidates(timezone.now()).filter(pk=self.submission.pk).exists()
        )
        with override_settings(HYBRID_COACH_SYSTEM_ENABLED=True):
            manual = reverse(
                "crush_lu:coach_offer_self_booking", args=[self.submission.pk]
            )
            self.assertEqual(self.client.post(manual).status_code, 409)
        self.assertEqual(
            self.client.get(
                reverse("crush_lu:book_screening", args=[token])
            ).status_code,
            404,
        )

    def test_live_invitation_cannot_be_taken_via_other_coach_tools(self):
        self._offer()
        self.client.force_login(self.other_coach_user)
        url = reverse("crush_lu:coach_reassign_submission", args=[self.submission.pk])
        self.client.post(url, {"action": "claim"})
        self.client.post(
            url, {"action": "reassign", "target_coach_id": self.other_coach.pk}
        )
        resp = self.client.post(
            reverse("api_coach_claim_submission"),
            {"submission_id": self.submission.pk},
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 409)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.coach_id, self.coach.pk)
        self.assertEqual(self._invite().status, "offered")

    def test_early_call_completion_releases_the_future_booking(self):
        self._offer()
        self.client.force_login(self.member.user)
        self._reply(self._invite().revision)
        self.client.force_login(self.coach_user)
        url = reverse(
            "crush_lu:coach_mark_review_call_complete", args=[self.submission.pk]
        )
        self.client.post(url)
        self.assertEqual(self._invite().status, "cancelled")
        self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())

    def test_dst_gaps_and_folds_are_refused(self):
        for day in ("2027-03-28", "2027-10-31"):
            with self.subTest(day=day), patch(
                "django.utils.timezone.now",
                return_value=timezone.datetime.fromisoformat(day + "T00:00:00+00:00"),
            ):
                # The simulated date is beyond the original login's expiry.
                self.client.force_login(self.coach_user)
                ProfileSubmission.objects.filter(pk=self.submission.pk).update(
                    assigned_at=timezone.now()
                )
                self.client.post(
                    self.coach_url, {"action": "offer", "start_1": day + "T02:30"}
                )
                self.assertFalse(VerificationCallInvite.objects.exists())
                self.client.post(
                    self.coach_url, {"action": "offer", "start_1": day + "T04:30"}
                )
                self.assertEqual(
                    self._invite()
                    .first.astimezone(timezone.get_default_timezone())
                    .hour,
                    4,
                )
                self._invite().delete()

    def test_paused_review_cannot_be_booked(self):
        self._offer()
        self.client.force_login(self.member.user)
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(is_paused=True)
        self._reply(self._invite().revision)
        self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())

    def test_profile_that_leaves_the_call_queue_cannot_be_booked(self):
        self._offer()
        self.client.force_login(self.member.user)
        for status in ("rejected", "verified"):
            with self.subTest(status=status):
                self.CrushProfile.objects.filter(pk=self.member.pk).update(
                    verification_status=status
                )
                self._reply(self._invite().revision)
                self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())

    def test_premium_coach_change_is_rechecked_when_member_replies(self):
        self._offer()
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            assigned_coach=self.other_coach
        )
        self.client.force_login(self.member.user)
        with patch.object(
            self.CrushProfile, "has_active_premium", property(lambda _: True)
        ):
            self._reply(self._invite().revision)
        self.assertFalse(ScreeningSlot.objects.filter(status="booked").exists())
