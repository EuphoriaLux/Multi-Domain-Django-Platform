"""crush-admin changes a member's verification through the shared helpers.

Verification review of 2026-12-13:

* M5: the approve actions re-stamped ``approved_at`` on members who were
  already verified (ending their Connect real-person badge and video
  admission, both pinned to that date) and kept the method an earlier
  verification had left behind.
* M6: the reject action left the approval date, the method and the photo
  attestation on a rejected profile.
* M7: "Request revision" on a verified member flipped the review row and
  emailed the member while the profile stayed approved.
* M8: on the change form, "Verification status" and "Approved" could be
  saved telling two different stories.
* M13: the bulk "deactivate coach" actions use ``queryset.update()``, so the
  coach kept staff access.
* M3: an administrator cannot approve a member under 18 either.
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory
from django.utils import timezone

from crush_lu.admin.profiles import (
    CrushCoachAdmin,
    CrushProfileAdmin,
    CrushProfileAdminForm,
    ProfileSubmissionAdmin,
)
from crush_lu.models import (
    CrushCoach,
    CrushProfile,
    PremiumMembership,
    ProfileSubmission,
)
from crush_lu.tests.test_coach_unverified_profiles import CoachUnverifiedBase
from crush_lu.tests.test_underage_never_verified import _born, _link_luxid

User = get_user_model()

UNDER_18 = "under 18"


class _AdminBase(CoachUnverifiedBase):
    def setUp(self):
        super().setUp()
        self.admin_user = User.objects.create_superuser(
            username="root@example.com", email="root@example.com", password="x"
        )
        self.request = RequestFactory().post("/crush-admin/")
        self.request.user = self.admin_user
        self.request.session = {}
        self.request._messages = FallbackStorage(self.request)

    def _said(self):
        return " | ".join(str(m) for m in self.request._messages)

    def _verified(self, email, method="coach_event", days_ago=30, **extra):
        return self._profile(
            email,
            status="verified",
            is_approved=True,
            approved_at=timezone.now() - timedelta(days=days_ago),
            verification_method=method,
            **extra,
        )

    def _called(self, profile, **extra):
        """A review whose screening call took place."""
        extra.setdefault("status", "pending")
        return ProfileSubmission.objects.create(
            profile=profile, review_call_completed=True, **extra
        )

    def _fresh(self, profile):
        return CrushProfile.objects.get(pk=profile.pk)


class ApproveSelectedProfilesTests(_AdminBase):
    """M5 on the Crush profiles list."""

    def _approve(self, *profiles):
        CrushProfileAdmin(CrushProfile, AdminSite()).approve_profiles(
            self.request, CrushProfile.objects.filter(pk__in=[p.pk for p in profiles])
        )

    def test_a_new_approval_is_dated_and_recorded_as_admin(self):
        member = self._profile("new@example.com")
        self._called(member)
        self._approve(member)
        member = self._fresh(member)
        self.assertEqual(member.verification_status, "verified")
        self.assertTrue(member.is_approved)
        self.assertEqual(member.verification_method, "admin")
        self.assertIsNotNone(member.approved_at)

    def test_an_already_verified_member_is_left_exactly_as_they_are(self):
        member = self._verified("old@example.com")
        approved_at = member.approved_at
        self._called(member, status="approved")
        self._approve(member)
        member = self._fresh(member)
        self.assertEqual(member.approved_at, approved_at)
        self.assertEqual(member.verification_method, "coach_event")
        self.assertIn("already verified and left unchanged", self._said())

    def test_a_method_left_behind_by_an_earlier_verification_is_not_kept(self):
        member = self._profile("stale@example.com", verification_method="luxid")
        self._called(member)
        self._approve(member)
        self.assertEqual(self._fresh(member).verification_method, "admin")

    def test_an_administrator_may_lift_a_rejection(self):
        """D6: the door and administrators are the two who can."""
        member = self._profile("again@example.com", status="rejected")
        self._called(member, status="rejected")
        self._approve(member)
        self.assertEqual(self._fresh(member).verification_status, "verified")

    def test_a_member_under_18_is_skipped_with_a_reason(self):
        minor = self._profile("minor@example.com", date_of_birth=_born(17))
        adult = self._profile("adult@example.com", date_of_birth=_born(30))
        self._called(minor)
        self._called(adult)
        self._approve(minor, adult)
        self.assertEqual(self._fresh(minor).verification_status, "pending")
        self.assertEqual(self._fresh(adult).verification_status, "verified")
        self.assertIn(UNDER_18, self._said())
        self.assertNotIn("already verified", self._said())


@patch("crush_lu.admin.profiles.notify_profile_revision")
@patch("crush_lu.admin.profiles.notify_profile_rejected")
@patch("crush_lu.admin.profiles.notify_profile_approved")
class ReviewListActionsTests(_AdminBase):
    """M5, M6 and M7 on the profile reviews list."""

    def _run(self, action, *submissions):
        model_admin = ProfileSubmissionAdmin(ProfileSubmission, AdminSite())
        getattr(model_admin, action)(
            self.request,
            ProfileSubmission.objects.filter(pk__in=[s.pk for s in submissions]),
        )

    def test_approving_verifies_the_member_and_tells_them(
        self, approved, rejected, revision
    ):
        member = self._profile("new@example.com")
        submission = self._called(member)
        self._run("bulk_approve_profiles", submission)
        member = self._fresh(member)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "approved")
        self.assertEqual(member.verification_status, "verified")
        self.assertEqual(member.verification_method, "admin")
        approved.assert_called_once()

    def test_approving_a_verified_member_only_closes_the_review(
        self, approved, rejected, revision
    ):
        member = self._verified("old@example.com", method="luxid")
        approved_at = member.approved_at
        submission = self._called(member)
        self._run("bulk_approve_profiles", submission)
        member = self._fresh(member)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "approved")
        self.assertEqual(member.approved_at, approved_at)
        self.assertEqual(member.verification_method, "luxid")
        # Nothing changed for the member: no second approval email.
        approved.assert_not_called()

    def test_approving_skips_a_member_under_18_and_keeps_the_review_open(
        self, approved, rejected, revision
    ):
        member = self._profile("minor@example.com", date_of_birth=_born(17))
        submission = self._called(member)
        self._run("bulk_approve_profiles", submission)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "pending")
        self.assertEqual(self._fresh(member).verification_status, "pending")
        self.assertIn(UNDER_18, self._said())
        approved.assert_not_called()

    def test_luxid_s_own_date_counts_when_the_profile_date_was_retyped(
        self, approved, rejected, revision
    ):
        member = self._profile("retyped@example.com", date_of_birth=_born(30))
        _link_luxid(member.user, _born(16).isoformat())
        submission = self._called(member)
        self._run("bulk_approve_profiles", submission)
        self.assertEqual(self._fresh(member).verification_status, "pending")
        approved.assert_not_called()

    def test_rejecting_takes_the_approval_date_and_method_away(
        self, approved, rejected, revision
    ):
        member = self._verified(
            "bye@example.com",
            photo_verification_key="users/1/photos/a.jpg",
            photo_verified_at=timezone.now(),
        )
        submission = self._called(member, status="approved")
        self._run("bulk_reject_profiles", submission)
        member = self._fresh(member)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "rejected")
        self.assertEqual(member.verification_status, "rejected")
        self.assertFalse(member.is_approved)
        self.assertIsNone(member.approved_at)
        self.assertEqual(member.verification_method, "")
        self.assertEqual(member.photo_verification_key, "")
        self.assertFalse(member.is_photo_verified)
        rejected.assert_called_once()

    def test_rejecting_twice_tells_the_member_once(self, approved, rejected, revision):
        member = self._profile("twice@example.com")
        submission = self._called(member)
        self._run("bulk_reject_profiles", submission)
        self._run("bulk_reject_profiles", submission)
        self.assertEqual(self._fresh(member).verification_status, "rejected")
        rejected.assert_called_once()

    def test_a_verified_member_is_not_sent_back_for_a_revision(
        self, approved, rejected, revision
    ):
        member = self._verified("keep@example.com")
        submission = self._called(member, status="approved")
        self._run("bulk_request_revision", submission)
        member = self._fresh(member)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "approved")
        self.assertEqual(member.verification_status, "verified")
        self.assertIn("a verified member is not sent back", self._said())
        revision.assert_not_called()

    def test_a_pending_member_is_still_sent_back_for_a_revision(
        self, approved, rejected, revision
    ):
        member = self._profile("fix@example.com")
        submission = self._called(member)
        self._run("bulk_request_revision", submission)
        member = self._fresh(member)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "revision")
        self.assertEqual(submission.revision_round, 1)
        self.assertEqual(member.verification_status, "incomplete")
        revision.assert_called_once()


class ChangeFormTests(_AdminBase):
    """M8: "Verification status" and "Approved" tell one story."""

    def _save(self, profile, changed, **fields):
        obj = CrushProfile.objects.get(pk=profile.pk)
        for name, value in fields.items():
            setattr(obj, name, value)
        CrushProfileAdmin(CrushProfile, AdminSite()).save_model(
            self.request, obj, SimpleNamespace(changed_data=list(changed)), True
        )
        return self._fresh(profile)

    def test_a_status_change_on_a_verified_member_is_no_longer_undone(self):
        """The box stayed ticked, so the model forced "verified" back."""
        member = self._verified("was@example.com")
        member = self._save(
            member, ["verification_status"], verification_status="rejected"
        )
        self.assertEqual(member.verification_status, "rejected")
        self.assertFalse(member.is_approved)
        self.assertIsNone(member.approved_at)
        self.assertEqual(member.verification_method, "")

    def test_unticking_approved_alone_makes_the_member_pending(self):
        """Not "verified but not approved", which each half of the code read
        its own way."""
        member = self._verified("untick@example.com")
        member = self._save(member, ["is_approved"], is_approved=False)
        self.assertEqual(member.verification_status, "pending")
        self.assertFalse(member.is_approved)
        self.assertIsNone(member.approved_at)

    def test_ticking_approved_alone_verifies_and_dates_the_approval(self):
        member = self._profile("tick@example.com")
        member = self._save(member, ["is_approved"], is_approved=True)
        self.assertEqual(member.verification_status, "verified")
        self.assertEqual(member.verification_method, "admin")
        self.assertIsNotNone(member.approved_at)

    def test_the_status_wins_when_both_fields_changed(self):
        member = self._profile("both@example.com")
        member = self._save(
            member,
            ["is_approved", "verification_status"],
            is_approved=True,
            verification_status="rejected",
        )
        self.assertEqual(member.verification_status, "rejected")
        self.assertFalse(member.is_approved)

    def test_a_method_the_administrator_picked_is_kept(self):
        member = self._profile("picked@example.com")
        member = self._save(
            member,
            ["verification_status", "verification_method"],
            verification_status="verified",
            verification_method="coach_call",
        )
        self.assertEqual(member.verification_method, "coach_call")

    def test_an_edit_elsewhere_leaves_the_approval_alone(self):
        member = self._verified("other@example.com")
        approved_at = member.approved_at
        member = self._save(member, ["location"], location="Esch")
        self.assertEqual(member.approved_at, approved_at)
        self.assertEqual(member.verification_method, "coach_event")


class ChangeFormAgeTests(_AdminBase):
    """M3 on the change form: a new approval of a member under 18 is refused.

    The form is given only the fields the rule reads. It is invalid for
    other reasons as well (required fields are missing), so the tests look
    for the rule's own message, never for ``is_valid()``.
    """

    def _errors(self, profile, **data):
        form = CrushProfileAdminForm(data, instance=profile)
        form.is_valid()
        return " | ".join(form.non_field_errors())

    def test_setting_a_minor_to_verified_is_refused(self):
        member = self._profile("minor@example.com", date_of_birth=_born(17))
        errors = self._errors(
            member,
            verification_status="verified",
            date_of_birth=_born(17).isoformat(),
        )
        self.assertIn(UNDER_18, errors)

    def test_ticking_approved_for_a_minor_is_refused(self):
        member = self._profile("minor2@example.com", date_of_birth=_born(17))
        errors = self._errors(
            member,
            verification_status="pending",
            is_approved="on",
            date_of_birth=_born(17).isoformat(),
        )
        self.assertIn(UNDER_18, errors)

    def test_retyping_the_date_in_the_form_does_not_get_past_luxid_s_date(self):
        member = self._profile("luxid@example.com", date_of_birth=_born(30))
        _link_luxid(member.user, _born(16).isoformat())
        errors = self._errors(
            member,
            verification_status="verified",
            date_of_birth=_born(30).isoformat(),
        )
        self.assertIn(UNDER_18, errors)

    def test_an_adult_is_not_refused(self):
        member = self._profile("adult@example.com", date_of_birth=_born(30))
        errors = self._errors(
            member,
            verification_status="verified",
            date_of_birth=_born(30).isoformat(),
        )
        self.assertNotIn(UNDER_18, errors)

    def test_rejecting_a_minor_is_not_refused(self):
        member = self._profile("minor3@example.com", date_of_birth=_born(17))
        errors = self._errors(
            member,
            verification_status="rejected",
            date_of_birth=_born(17).isoformat(),
        )
        self.assertNotIn(UNDER_18, errors)

    def test_an_approval_that_already_stands_is_not_this_save_s_decision(self):
        """Editing another field of an already verified profile still saves."""
        member = self._verified("stands@example.com", date_of_birth=_born(17))
        errors = self._errors(
            member,
            verification_status="verified",
            is_approved="on",
            date_of_birth=_born(17).isoformat(),
        )
        self.assertNotIn(UNDER_18, errors)


class DeactivateCoachTests(_AdminBase):
    """M13: a coach deactivated from the list loses staff access too."""

    def _run(self, action, *coaches):
        with patch("crush_lu.admin.profiles._notify_google_indexing_for_coaches"):
            getattr(CrushCoachAdmin(CrushCoach, AdminSite()), action)(
                self.request,
                CrushCoach.objects.filter(pk__in=[c.pk for c in coaches]),
            )

    def setUp(self):
        super().setUp()
        self.coach_user.refresh_from_db()
        # Granted when the coach was created.
        self.assertTrue(self.coach_user.is_staff)

    def test_deactivating_from_the_list_revokes_staff_access(self):
        self._run("deactivate_coaches", self.coach)
        self.coach_user.refresh_from_db()
        self.assertFalse(self.coach_user.is_staff)
        self.other_coach_user.refresh_from_db()
        self.assertTrue(self.other_coach_user.is_staff)

    def test_the_dating_variant_revokes_it_as_well(self):
        self._run("deactivate_coach_allow_dating", self.coach)
        self.coach_user.refresh_from_db()
        self.assertFalse(self.coach_user.is_staff)

    def test_activating_from_the_list_gives_it_back(self):
        self._run("deactivate_coaches", self.coach)
        self._run("activate_coaches", self.coach)
        self.coach_user.refresh_from_db()
        self.assertTrue(self.coach_user.is_staff)

    def test_an_administrator_who_is_also_a_coach_keeps_their_access(self):
        self.coach_user.is_superuser = True
        self.coach_user.save(update_fields=["is_superuser"])
        self._run("deactivate_coaches", self.coach)
        self.coach_user.refresh_from_db()
        self.assertTrue(self.coach_user.is_staff)

    def test_the_administrator_is_told_about_premium_members_left_behind(self):
        member = self._profile("premium@example.com", assigned_coach=self.coach)
        PremiumMembership.objects.create(
            user=member.user, coach=self.coach, status="active"
        )
        self._run("deactivate_coaches", self.coach)
        self.assertIn("still has 1 Premium member(s)", self._said())

    def test_no_warning_without_premium_members(self):
        self._profile("free@example.com", assigned_coach=self.coach)
        self._run("deactivate_coaches", self.coach)
        self.assertNotIn("Premium member(s)", self._said())
