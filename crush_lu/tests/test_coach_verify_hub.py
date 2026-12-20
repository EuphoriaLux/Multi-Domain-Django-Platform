"""The coach "Verify" page and the "Coach call" verification method."""

from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import (
    CallAttempt,
    EventRegistration,
    ProfileSubmission,
    ScreeningSlot,
    VerificationCallInvite,
)
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CoachVerifyHubTests(CoachUnverifiedBase):
    def _hub(self):
        self.client.force_login(self.coach_user)
        return self.client.get(reverse("crush_lu:coach_verify_hub"))

    def test_counts_each_channel(self):
        waiting = self._profile(
            "waiting@example.com", phone_verified=True, phone_number="+352621000001"
        )
        called = self._profile(
            "called@example.com", phone_verified=True, phone_number="+352621000002"
        )
        CallAttempt.objects.create(
            profile=called, result="failed", failure_reason="no_answer"
        )
        self._profile("nophone@example.com")
        booked = self._profile("booked@example.com")
        EventRegistration.objects.create(
            event=self.event, user=booked.user, status="confirmed"
        )
        ProfileSubmission.objects.create(profile=waiting, status="pending")

        resp = self._hub()

        self.assertEqual(resp.status_code, 200)
        ctx = resp.context
        # Only the phone-verified member nobody has called yet.
        self.assertEqual(ctx["call_count"], 1)
        self.assertEqual(ctx["request_count"], 1)
        self.assertEqual(ctx["next_event"], self.event)
        self.assertEqual(ctx["door_count"], 1)
        self.assertEqual(ctx["unverified_count"], 4)

    @override_settings(CONNECT_REAL_PERSON_CHECK_ENABLED=False)
    def test_badge_card_hidden_while_its_switch_is_off(self):
        resp = self._hub()
        self.assertNotContains(resp, 'data-verify-card="badges"')
        self.assertContains(resp, 'data-verify-card="calls"')

    @override_settings(
        CONNECT_REAL_PERSON_CHECK_ENABLED=True,
        CONNECT_REAL_PERSON_BADGE_VISIBLE=False,
    )
    def test_badge_card_says_when_members_cannot_see_the_badge(self):
        resp = self._hub()
        self.assertContains(resp, 'data-verify-card="badges"')
        self.assertContains(resp, "data-badge-hidden")

    def test_no_event_falls_back_to_the_event_list(self):
        self.event.is_cancelled = True
        self.event.save(update_fields=["is_cancelled"])
        resp = self._hub()
        self.assertIsNone(resp.context["next_event"])
        self.assertContains(resp, reverse("crush_lu:coach_event_list"))

    def test_menu_has_one_verify_entry(self):
        resp = self._hub()
        content = resp.content.decode()
        self.assertIn(reverse("crush_lu:coach_verify_hub"), content)
        self.assertNotIn("Unverified Profiles</", content)

    def test_hub_links_the_verification_history(self):
        resp = self._hub()
        self.assertContains(resp, "data-verify-history-link")
        self.assertContains(resp, reverse("crush_lu:coach_verification_history"))

    def test_non_coach_is_turned_away(self):
        member = self._user("member@example.com")
        self.client.force_login(member)
        resp = self.client.get(reverse("crush_lu:coach_verify_hub"))
        self.assertNotEqual(resp.status_code, 200)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CoachQueueStepTests(CoachUnverifiedBase):
    """The hub and the call list should send a coach to the same step."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.coach_user)
        self.member = self._profile(
            "queue@example.com", phone_verified=True, phone_number="+352621000001"
        )
        self.submission = ProfileSubmission.objects.create(
            profile=self.member, coach=self.coach, status="pending"
        )
        self.workspace = reverse(
            "crush_lu:coach_verify_workspace", args=[self.member.pk]
        )

    def _check_step(self, step, label, invite_state=None):
        for url in (reverse("crush_lu:coach_verify_hub"), self._list_url()):
            with self.subTest(queue=url):
                response = self.client.get(url)
                self.assertContains(response, f'href="{self.workspace}#{step}"')
                self.assertContains(response, label)
                if invite_state:
                    self.assertContains(
                        response, f'data-call-invite-state="{invite_state}"'
                    )

    def _approve_main(self):
        self.member.photo_review_states.create(
            photo_field="photo_1",
            photo_key=self.member.photo_1.name,
            status="approved",
            reviewed_by=self.coach,
        )

    def test_flagged_extra_is_settled_until_replaced(self):
        self._check_step("photos", "Review photos")
        self._approve_main()
        self.CrushProfile.objects.filter(pk=self.member.pk).update(photo_2="extra.jpg")
        self._check_step("photos", "Review photos")
        self.member.photo_review_states.create(
            photo_field="photo_2",
            photo_key="extra.jpg",
            status="needs_revision",
            reviewed_by=self.coach,
        )
        self._check_step("schedule", "Suggest call times")
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            photo_2="replaced.jpg"
        )
        self._check_step("photos", "Review photos")

    def test_no_upload_still_allows_early_outreach(self):
        self.CrushProfile.objects.filter(pk=self.member.pk).update(photo_1="")
        self._check_step("schedule", "Suggest call times")

    def test_invite_and_call_result_update_both_queues(self):
        self._approve_main()
        start = timezone.now() + timedelta(days=1)
        invite = VerificationCallInvite.objects.create(
            coach=self.coach, submission=self.submission, status="offered", first=start
        )
        self._check_step("schedule", "View invitation", "offered")
        invite.status = "requested"
        invite.save()
        self._check_step("schedule", "Suggest call times", "requested")
        invite.status = "booked"
        invite.slot = ScreeningSlot.objects.create(
            coach=self.coach,
            submission=self.submission,
            status="booked",
            start_at=start,
            end_at=start + timedelta(minutes=15),
        )
        invite.save()
        self._check_step("schedule", "View call details", "booked")
        self.assertEqual(
            self.client.get(reverse("crush_lu:coach_verify_hub")).context[
                "new_signup_count"
            ],
            1,
        )

        past = timezone.now() - timedelta(hours=1)
        ScreeningSlot.objects.filter(pk=invite.slot_id).update(
            start_at=past, end_at=past + timedelta(minutes=15)
        )
        self._check_step("outcome-box", "Log call outcome", "past")
        CallAttempt.objects.create(
            submission=self.submission,
            coach=self.coach,
            result="failed",
            failure_reason="no_answer",
        )
        self._check_step("schedule", "Suggest call times", "past")
        CallAttempt.objects.create(
            submission=self.submission, coach=self.coach, result="success"
        )
        self._check_step("outcome-box", "Verification outcome", "past")
        invite.status = "offered"
        invite.slot = None
        invite.save()
        self._check_step("schedule", "View invitation", "offered")


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CoachCallMethodTests(CoachUnverifiedBase):
    def _post(self, profile, **extra):
        self._approve_main(profile)
        data = {"confirm": "yes", "photo_key": profile.photo_1.name}
        data.update(extra)
        self.client.force_login(self.coach_user)
        with patch("crush_lu.views_coach._run_post_verification_side_effects"):
            return self.client.post(
                reverse(
                    "crush_lu:coach_verify_member", kwargs={"user_id": profile.user_id}
                ),
                data,
            )

    def test_on_a_call_is_saved_as_coach_call_and_not_in_person(self):
        profile = self._profile("call@example.com")
        self._post(profile, how="call")
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "verified")
        self.assertEqual(profile.verification_method, "coach_call")
        self.assertFalse(profile.has_attended_event)

    def test_another_way_stays_admin(self):
        profile = self._profile("other@example.com")
        self._post(profile, how="other")
        profile.refresh_from_db()
        self.assertEqual(profile.verification_method, "admin")

    def test_form_preselects_call_after_a_recent_reached_call(self):
        profile = self._profile("reached@example.com")
        overview = reverse("crush_lu:coach_verify_workspace", args=[profile.pk])
        self.client.force_login(self.coach_user)
        self.assertFalse(self.client.get(overview).context["verify_via_call"])
        self.assertTrue(
            self.client.get(overview + "?via=call").context["verify_via_call"]
        )
        CallAttempt.objects.create(profile=profile, result="success")
        self.assertTrue(self.client.get(overview).context["verify_via_call"])
        CallAttempt.objects.filter(profile=profile).update(
            attempt_date=timezone.now() - timedelta(days=30)
        )
        self.assertFalse(self.client.get(overview).context["verify_via_call"])
