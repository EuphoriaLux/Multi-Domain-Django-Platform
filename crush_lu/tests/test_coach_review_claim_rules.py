"""The older coach pages follow the same rules as the call queue and the door.

Verification review of 2026-12-13:

* M2: the review page only asked whether the coach held the review, so a
  coach could approve their own profile, a banned account, or a member who
  had since chosen another coach as Premium.
* D6 (owner decision): a rejection is lifted only by a coach who sees the
  member at an event or by an administrator, never from a remote coach page.
* M9: the "Claim review" and "Reassign" buttons and the team claim API wrote
  the coach onto the review directly. They now go through the call-queue
  claim rules.
* D5 / M14 (owner decision): a Premium member belongs to the coach they
  chose, until that coach is deactivated. A coach who is only away keeps
  them.
"""

import json
from datetime import timedelta

from django.test import override_settings
from django.utils import timezone

from crush_lu.models import CrushCoach, PremiumMembership, ProfileSubmission
from crush_lu.services.verification_claim import (
    CLAIM_QUIET_DAYS,
    ClaimError,
    claim_member,
    claim_state,
)
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)

LIFT_REFUSAL = "Only a coach who sees them at an event"


class _CoachPagesBase(CoachUnverifiedBase):
    def setUp(self):
        super().setUp()
        self.member = self._profile("pending@example.com", name="Penny")
        self.client.force_login(self.coach_user)

    def _own_profile(self, user=None):
        """A coach who is also a member."""
        return self.CrushProfile.objects.create(
            user=user or self.coach_user,
            gender="M",
            location="Luxembourg",
            verification_status="pending",
            photo_1="users/1/photos/coach.jpg",
        )

    def _review(self, profile=None, coach="mine", **extra):
        """An open review; ``coach="mine"`` is held by the logged-in coach."""
        extra.setdefault("status", "pending")
        if coach == "mine":
            coach = self.coach
        if coach is not None:
            extra.setdefault("assigned_at", timezone.now())
        return ProfileSubmission.objects.create(
            profile=profile or self.member, coach=coach, **extra
        )

    def _make_premium(self, profile, coach):
        self.CrushProfile.objects.filter(pk=profile.pk).update(
            assigned_coach=coach, assigned_coach_at=timezone.now()
        )
        PremiumMembership.objects.create(
            user=profile.user, coach=coach, status="active"
        )
        profile.refresh_from_db()

    def _third_coach(self):
        user = self._user("coach3@example.com", first_name="Eli")
        return CrushCoach.objects.create(
            user=user, is_active=True, max_active_reviews=10
        )


@override_settings(**CRUSH_LU_URL_SETTINGS)
class ReviewPageRefusalTests(_CoachPagesBase):
    """M2 and D6 on ``/coach/review/<id>/``."""

    def _approve(self, submission):
        return self.client.post(
            f"/en/coach/review/{submission.pk}/",
            {"status": "approved", "coach_notes": "ok", "feedback_to_user": ""},
            follow=True,
        )

    def _assert_refused(self, response, submission, text, status="pending"):
        self.assertContains(response, text)
        submission.refresh_from_db()
        profile = self.CrushProfile.objects.get(pk=submission.profile_id)
        self.assertEqual(submission.status, "pending")
        self.assertIsNone(submission.reviewed_at)
        self.assertEqual(profile.verification_status, status)
        self.assertFalse(profile.is_approved)

    def test_a_pending_member_is_verified_on_a_call_as_before(self):
        submission = self._review(review_call_completed=True)
        self._approve(submission)
        self.member.refresh_from_db()
        submission.refresh_from_db()
        self.assertEqual(submission.status, "approved")
        self.assertEqual(self.member.verification_status, "verified")
        self.assertEqual(self.member.verification_method, "coach_call")
        # The verifying coach becomes the member's coach.
        self.assertEqual(self.member.assigned_coach_id, self.coach.pk)

    def test_a_coach_cannot_approve_their_own_profile(self):
        submission = self._review(self._own_profile(), review_call_completed=True)
        response = self._approve(submission)
        self._assert_refused(response, submission, "your own profile")

    def test_a_banned_member_is_not_approved(self):
        self.UserDataConsent.objects.filter(user=self.member.user).update(
            crushlu_banned=True
        )
        submission = self._review(review_call_completed=True)
        response = self._approve(submission)
        self._assert_refused(response, submission, "banned from Crush.lu")

    def test_a_switched_off_account_is_not_approved(self):
        self.member.user.is_active = False
        self.member.user.save(update_fields=["is_active"])
        submission = self._review(review_call_completed=True)
        response = self._approve(submission)
        self._assert_refused(response, submission, "account is not active")

    def test_a_member_who_chose_another_coach_as_premium_is_not_approved(self):
        submission = self._review(review_call_completed=True)
        self._make_premium(self.member, self.other_coach)
        response = self._approve(submission)
        self._assert_refused(response, submission, "verified by their own coach")

    def test_a_rejected_member_is_not_approved_again_from_this_page(self):
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            verification_status="rejected"
        )
        submission = self._review(review_call_completed=True)
        response = self._approve(submission)
        self._assert_refused(response, submission, LIFT_REFUSAL, status="rejected")


@override_settings(**CRUSH_LU_URL_SETTINGS)
class ClaimAndReassignButtonTests(_CoachPagesBase):
    """M9 on ``/coach/submission/<id>/reassign/``."""

    def _post(self, submission, **data):
        return self.client.post(
            f"/en/coach/submission/{submission.pk}/reassign/", data, follow=True
        )

    def _holder(self, submission):
        submission.refresh_from_db()
        return submission.coach_id

    def test_claim_takes_a_review_nobody_holds(self):
        submission = self._review(coach=None)
        self._post(submission, action="claim")
        self.assertEqual(self._holder(submission), self.coach.pk)

    def test_claim_is_refused_while_another_coach_holds_the_member(self):
        submission = self._review(coach=self.other_coach)
        response = self._post(submission, action="claim")
        self.assertContains(response, "Dana is already on this member.")
        self.assertEqual(self._holder(submission), self.other_coach.pk)

    def test_claim_takes_over_once_the_other_coach_went_quiet(self):
        submission = self._review(
            coach=self.other_coach,
            assigned_at=timezone.now() - timedelta(days=CLAIM_QUIET_DAYS + 1),
        )
        self._post(submission, action="claim")
        self.assertEqual(self._holder(submission), self.coach.pk)

    def test_claim_is_refused_for_the_coach_s_own_profile(self):
        submission = self._review(self._own_profile(), coach=None)
        response = self._post(submission, action="claim")
        self.assertContains(response, "You cannot take your own profile.")
        self.assertIsNone(self._holder(submission))

    def test_claim_is_refused_for_a_premium_member_of_another_coach(self):
        submission = self._review(coach=None)
        self._make_premium(self.member, self.other_coach)
        response = self._post(submission, action="claim")
        self.assertContains(response, "This Premium member chose Dana")
        self.assertIsNone(self._holder(submission))

    def test_claim_does_not_rewrite_a_closed_review(self):
        submission = self._review(
            coach=self.other_coach, status="approved", reviewed_at=timezone.now()
        )
        response = self._post(submission, action="claim")
        self.assertContains(response, "This review is closed.")
        self.assertEqual(self._holder(submission), self.other_coach.pk)

    def test_the_holding_coach_can_hand_the_member_over(self):
        submission = self._review()
        self._post(submission, action="reassign", target_coach_id=self.other_coach.pk)
        self.assertEqual(self._holder(submission), self.other_coach.pk)

    def test_a_bystander_cannot_reassign_a_member_a_coach_holds(self):
        third = self._third_coach()
        submission = self._review(coach=self.other_coach)
        response = self._post(submission, action="reassign", target_coach_id=third.pk)
        self.assertContains(response, "Dana is already on this member.")
        self.assertEqual(self._holder(submission), self.other_coach.pk)

    def test_an_administrator_can_reassign_a_member_a_coach_holds(self):
        self.coach_user.is_superuser = True
        self.coach_user.save(update_fields=["is_superuser"])
        third = self._third_coach()
        submission = self._review(coach=self.other_coach)
        self._post(submission, action="reassign", target_coach_id=third.pk)
        self.assertEqual(self._holder(submission), third.pk)

    def test_reassign_never_gives_a_coach_their_own_profile(self):
        submission = self._review(self._own_profile(self.other_coach_user))
        response = self._post(
            submission, action="reassign", target_coach_id=self.other_coach.pk
        )
        self.assertContains(response, "A coach cannot review their own profile.")
        self.assertEqual(self._holder(submission), self.coach.pk)

    def test_a_premium_member_is_only_handed_to_the_coach_they_chose(self):
        third = self._third_coach()
        submission = self._review()
        self._make_premium(self.member, self.other_coach)
        response = self._post(submission, action="reassign", target_coach_id=third.pk)
        self.assertContains(response, "This Premium member chose Dana")
        self.assertEqual(self._holder(submission), self.coach.pk)

        self._post(submission, action="reassign", target_coach_id=self.other_coach.pk)
        self.assertEqual(self._holder(submission), self.other_coach.pk)

    def test_reassign_does_not_rewrite_a_closed_review(self):
        submission = self._review(status="rejected", reviewed_at=timezone.now())
        response = self._post(
            submission, action="reassign", target_coach_id=self.other_coach.pk
        )
        self.assertContains(response, "This review is closed.")
        self.assertEqual(self._holder(submission), self.coach.pk)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TeamClaimApiTests(_CoachPagesBase):
    """M9 on ``/api/coach/team/claim/``."""

    def _claim(self, submission):
        return self.client.post(
            "/api/coach/team/claim/",
            data=json.dumps({"submission_id": submission.pk}),
            content_type="application/json",
        )

    def test_a_free_review_is_claimed(self):
        submission = self._review(coach=None)
        response = self._claim(submission)
        self.assertEqual(response.status_code, 200, response.content)
        submission.refresh_from_db()
        self.assertEqual(submission.coach_id, self.coach.pk)

    def test_the_coach_s_own_profile_is_refused(self):
        submission = self._review(self._own_profile(), coach=None)
        response = self._claim(submission)
        self.assertEqual(response.status_code, 403, response.content)
        submission.refresh_from_db()
        self.assertIsNone(submission.coach_id)

    def test_a_member_another_coach_holds_is_refused(self):
        submission = self._review(coach=self.other_coach)
        response = self._claim(submission)
        self.assertEqual(response.status_code, 409, response.content)
        self.assertIn("Dana is already on this member.", response.json()["error"])
        submission.refresh_from_db()
        self.assertEqual(submission.coach_id, self.other_coach.pk)

    def test_a_premium_member_of_another_coach_is_refused(self):
        submission = self._review(coach=None)
        self._make_premium(self.member, self.other_coach)
        response = self._claim(submission)
        self.assertEqual(response.status_code, 409, response.content)
        submission.refresh_from_db()
        self.assertIsNone(submission.coach_id)


class PremiumLockTests(_CoachPagesBase):
    """D5 / M14: the lock follows the chosen coach until they are deactivated."""

    def setUp(self):
        super().setUp()
        self._make_premium(self.member, self.other_coach)

    def _state(self, coach=None):
        self.member.refresh_from_db()
        return claim_state(coach or self.coach, self.member).kind

    def test_another_coach_cannot_take_a_premium_member(self):
        self.assertEqual(self._state(), "premium_other")
        with self.assertRaises(ClaimError) as raised:
            claim_member(self.coach, self.member)
        self.assertEqual(raised.exception.code, "premium_other")

    def test_the_chosen_coach_can(self):
        self.assertEqual(self._state(self.other_coach), "free")
        submission = claim_member(self.other_coach, self.member)
        self.assertEqual(submission.coach_id, self.other_coach.pk)

    def test_a_coach_who_is_only_away_keeps_their_member(self):
        CrushCoach.objects.filter(pk=self.other_coach.pk).update(is_away=True)
        self.assertEqual(self._state(), "premium_other")
        self.assertTrue(self.member.premium_locked_to_other_coach(self.coach))

    def test_the_lock_opens_when_the_chosen_coach_is_deactivated(self):
        CrushCoach.objects.filter(pk=self.other_coach.pk).update(is_active=False)
        self.assertEqual(self._state(), "free")
        self.assertIsNone(self.member.premium_coach_lock)
        submission = claim_member(self.coach, self.member)
        self.assertEqual(submission.coach_id, self.coach.pk)

    def test_the_lock_opens_when_the_coach_s_login_is_switched_off(self):
        self.other_coach_user.is_active = False
        self.other_coach_user.save(update_fields=["is_active"])
        self.assertEqual(self._state(), "free")

    def test_the_member_s_choice_beats_a_coach_who_took_them_first(self):
        """Their coach does not wait out another coach's quiet week."""
        self._review(coach=self.coach)
        self.assertEqual(self._state(self.other_coach), "free")
        submission = claim_member(self.other_coach, self.member)
        self.assertEqual(submission.coach_id, self.other_coach.pk)

    def test_a_member_without_premium_is_locked_to_nobody(self):
        PremiumMembership.objects.filter(user=self.member.user).update(
            status="cancelled"
        )
        # The coach stays their coach (a free contact), without the lock.
        self.assertEqual(self.member.assigned_coach_id, self.other_coach.pk)
        self.assertEqual(self._state(), "free")


@override_settings(**CRUSH_LU_URL_SETTINGS)
class PremiumMemberOnTheCoachPanelTests(_CoachPagesBase):
    """D5 on ``/coach/member/<id>/verify/``."""

    def setUp(self):
        super().setUp()
        self._make_premium(self.member, self.other_coach)
        self._approve_main(self.member)

    def _verify(self):
        return self.client.post(
            f"/en/coach/member/{self.member.user_id}/verify/",
            {
                "confirm": "yes",
                "photo_key": self.member.photo_1.name,
                "how": "call",
            },
            follow=True,
        )

    def test_another_coach_is_refused_while_the_chosen_coach_is_active(self):
        response = self._verify()
        self.assertContains(response, "verified by their own coach")
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")

    def test_any_coach_may_verify_once_the_chosen_coach_is_deactivated(self):
        CrushCoach.objects.filter(pk=self.other_coach.pk).update(is_active=False)
        self._verify()
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "verified")
        # The member keeps the coach they chose until staff give them another.
        self.assertEqual(self.member.assigned_coach_id, self.other_coach.pk)
