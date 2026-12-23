"""The coach list "LuxID members not met yet".

A member who links LuxID is verified at once and so drops out of every list
that starts from unverified members. These pin who is on the new list, what
takes them off it, and that contacting them changes nothing but the call log.
"""

from datetime import timedelta
from unittest.mock import patch
from urllib.parse import unquote

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import (
    CallAttempt,
    ConnectRealPersonCheck,
    CrushConnectMembership,
    EmailPreference,
    EventRegistration,
    PremiumMembership,
    ProfileSubmission,
    UserBlock,
    UserDataConsent,
    UserReport,
)
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)

User = get_user_model()


class LuxidUnmetBase(CoachUnverifiedBase):
    _phone = 0

    def setUp(self):
        super().setUp()
        self.client.force_login(self.coach_user)

    def _member(self, name, *, luxid=True, days_ago=5, phone=True, **extra):
        LuxidUnmetBase._phone += 1
        if phone:
            extra.setdefault("phone_verified", True)
            extra.setdefault("phone_number", f"+3526910{self._phone:05d}")
        extra.setdefault("verification_method", "luxid")
        profile = self._profile(
            f"{name.lower()}@example.com", name=name, status="verified", **extra
        )
        self.CrushProfile.objects.filter(pk=profile.pk).update(
            approved_at=timezone.now() - timedelta(days=days_ago)
        )
        if luxid:
            SocialAccount.objects.create(
                user=profile.user, provider="luxid", uid=f"luxid-{profile.pk}"
            )
        profile.refresh_from_db()
        return profile

    def _list(self, **params):
        return self.client.get(reverse("crush_lu:coach_luxid_unmet"), params)

    def _listed(self, **params):
        return [p.display_name for p in self._list(**params).context["profiles"]]

    def _log(self, profile, outcome, **extra):
        return self.client.post(
            reverse("crush_lu:coach_luxid_log_contact", args=[profile.pk]),
            {"outcome": outcome, **extra},
        )


@override_settings(**CRUSH_LU_URL_SETTINGS)
class WhoIsListedTests(LuxidUnmetBase):
    def test_lists_luxid_members_newest_verification_first(self):
        self._member("Older", days_ago=90)
        self._member("Newer", days_ago=2)
        self._member("NoLuxid", luxid=False, verification_method="admin")
        self._profile("pending@example.com", name="Pending", status="pending")

        self.assertEqual(self._listed(), ["Newer", "Older"])

    def test_an_older_verification_with_luxid_linked_later_is_listed(self):
        self._member("Legacy", verification_method="legacy")
        self.assertEqual(self._listed(), ["Legacy"])

    def test_attending_an_event_takes_them_off_but_a_booking_does_not(self):
        met = self._member("Met")
        booked = self._member("Booked")
        EventRegistration.objects.create(
            event=self.event, user=met.user, status="attended"
        )
        EventRegistration.objects.create(
            event=self.event, user=booked.user, status="confirmed"
        )

        resp = self._list()

        self.assertEqual([p.display_name for p in resp.context["profiles"]], ["Booked"])
        self.assertContains(resp, "Verify Night")

    def test_members_a_coach_verified_in_person_or_on_a_call_are_not_listed(self):
        for method in ("coach_event", "premium_coach", "coach_call"):
            self._member(method.title(), verification_method=method)
        self.assertEqual(self._listed(), [])

    def test_a_reached_call_takes_them_off_wherever_it_was_logged(self):
        direct = self._member("Direct")
        CallAttempt.objects.create(profile=direct, result="success")

        reviewed = self._member("Reviewed")
        submission = ProfileSubmission.objects.create(
            profile=reviewed, status="approved"
        )
        CallAttempt.objects.create(submission=submission, result="success")

        screened = self._member("Screened")
        ProfileSubmission.objects.create(
            profile=screened, status="approved", review_call_completed=True
        )

        checked = self._member("Checked")
        check = ConnectRealPersonCheck.objects.create(
            profile=checked, coach=self.other_coach, status="passed", medium="voice"
        )
        CallAttempt.objects.create(
            profile=checked, real_person_check=check, result="success"
        )

        self.assertEqual(self._listed(), [])

    def test_no_answer_and_messages_keep_them_on(self):
        for index, attempt in enumerate(
            (
                {"result": "failed", "failure_reason": "no_answer"},
                {"result": "sms_sent"},
                {"result": "whatsapp_sent"},
            )
        ):
            CallAttempt.objects.create(profile=self._member(f"M{index}"), **attempt)
        self.assertCountEqual(self._listed(), ["M0", "M1", "M2"])

    def test_members_this_coach_must_not_contact_are_left_out(self):
        banned = self._member("Banned")
        UserDataConsent.objects.filter(user=banned.user).update(crushlu_banned=True)
        no_consent = self._member("NoConsent")
        UserDataConsent.objects.filter(user=no_consent.user).update(
            crushlu_consent_given=False
        )
        inactive = self._member("Inactive")
        User.objects.filter(pk=inactive.user_id).update(is_active=False)
        self._member("Paused", is_active=False)
        self._member("Fake", photo_review_status="flagged_fake")
        blocker = self._member("Blocker")
        UserBlock.objects.create(blocker=blocker.user, blocked=self.coach_user)
        reported = self._member("Reported")
        UserReport.objects.create(
            reporter=self.other_coach_user,
            reported_user=reported.user,
            reason="fake_profile",
        )
        declined = self._member("Declined")
        ConnectRealPersonCheck.objects.create(
            profile=declined,
            coach=self.other_coach,
            status="declined",
            decided_at=timezone.now() - timedelta(days=3),
        )
        being_checked = self._member("BeingChecked")
        ConnectRealPersonCheck.objects.create(
            profile=being_checked,
            coach=self.other_coach,
            lease_expires_at=timezone.now() + timedelta(hours=5),
        )

        self.assertEqual(self._listed(), [])

    def test_a_premium_member_is_listed_for_their_own_coach_only(self):
        premium = self._member("Premium", assigned_coach=self.coach)
        PremiumMembership.objects.create(
            user=premium.user,
            status="active",
            coach=self.coach,
            current_period_end=timezone.now() + timedelta(days=20),
        )
        self.assertEqual(self._listed(), ["Premium"])
        self.client.force_login(self.other_coach_user)
        self.assertEqual(self._listed(), [])

    def test_a_coach_who_is_a_member_does_not_see_themself(self):
        own = self._member("Own")
        type(self.coach).objects.filter(pk=self.coach.pk).update(user=own.user)
        self.client.force_login(own.user)
        self.assertEqual(self._listed(), [])


@override_settings(**CRUSH_LU_URL_SETTINGS)
class ListPageTests(LuxidUnmetBase):
    def test_chips_narrow_the_list_and_count(self):
        self._member("New", days_ago=3)
        old = self._member("Old", days_ago=60)
        CallAttempt.objects.create(
            profile=old, result="failed", failure_reason="no_answer", coach=self.coach
        )

        counts = {c["value"]: c["count"] for c in self._list().context["chips"]}

        self.assertEqual(counts, {"all": 2, "new": 1, "not_called": 1, "no_answer": 1})
        self.assertEqual(self._listed(show="new"), ["New"])
        self.assertEqual(self._listed(show="not_called"), ["New"])
        self.assertEqual(self._listed(show="no_answer"), ["Old"])
        self.assertEqual(self._listed(show="nonsense"), ["New", "Old"])

    def test_search_by_name_or_email(self):
        self._member("Alice")
        self._member("Bruno")
        self.assertEqual(self._listed(q="ali"), ["Alice"])
        self.assertEqual(self._listed(q="bruno@example"), ["Bruno"])

    def test_the_row_says_who_tried_even_during_a_badge_check(self):
        member = self._member("Tried")
        check = ConnectRealPersonCheck.objects.create(
            profile=member, coach=self.other_coach, status="unreachable"
        )
        CallAttempt.objects.create(
            profile=member,
            real_person_check=check,
            coach=self.other_coach,
            result="failed",
            failure_reason="no_answer",
            notes="private to the checking coach",
        )

        resp = self._list()

        self.assertContains(resp, "by Dana")
        self.assertNotContains(resp, "private to the checking coach")

    def test_connect_badge(self):
        member = self._member("Connected")
        self.assertNotContains(self._list(), "In Crush Connect")
        CrushConnectMembership.objects.create(
            user=member.user, onboarded_at=timezone.now()
        )
        self.assertContains(self._list(), "In Crush Connect")

    def test_call_and_text_links_need_a_verified_number(self):
        self._member("Silent", phone=False)
        resp = self._list()
        self.assertContains(resp, "No verified phone number")
        self.assertNotContains(resp, 'data-contact="call"')

        self._member("Marie", preferred_language="fr", phone_number="+352691999999")
        profile = self._list(q="marie").context["profiles"][0]
        self.assertEqual(profile.tel_href, "tel:+352691999999")
        # The text is in the member's language, whatever the coach reads.
        self.assertIn("Bonjour Marie, ici Cam de Crush.lu", unquote(profile.sms_href))

    def test_whatsapp_link_needs_opt_in_and_a_coach_without_a_crush_number(self):
        member = self._member("Wanda")
        self.assertNotContains(self._list(), 'data-contact="whatsapp"')

        prefs = EmailPreference.get_or_create_for_user(member.user)
        prefs.whatsapp_opt_in = True
        prefs.save()
        self.assertContains(self._list(), 'data-contact="whatsapp"')

        # Their wa.me link would open a personal WhatsApp.
        with patch(
            "crush_lu.views_coach_luxid.coach_whatsapp.has_inbox", return_value=True
        ):
            self.assertNotContains(self._list(), 'data-contact="whatsapp"')

    def test_number_of_queries_does_not_grow_with_the_list(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries():
            with CaptureQueriesContext(
                connection,
            ) as captured:
                self.assertEqual(self._list().status_code, 200)
            return len(captured)

        self._member("First")
        queries()  # warm the per-process caches
        one = queries()
        for index in range(6):
            self._member(f"More{index}")
        self.assertLessEqual(queries(), one)

    def test_german_and_french_pages_render(self):
        self._member("Lena")
        for lang, title in (
            ("de", "LuxID-Mitglieder ohne Kontakt"),
            ("fr", "Membres LuxID à rencontrer"),
        ):
            with self.subTest(lang=lang):
                page = self.client.get(f"/{lang}/coach/luxid-members/")
                self.assertContains(page, title)
                self.assertContains(page, "Lena")
                self.assertContains(self.client.get(f"/{lang}/coach/verify/"), title)

    def test_only_coaches_can_open_it(self):
        self.client.force_login(self._member("Plain").user)
        self.assertNotEqual(self._list().status_code, 200)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class LogContactTests(LuxidUnmetBase):
    def test_reached_is_logged_and_changes_nothing_else(self):
        member = self._member("Reach")
        before = self.CrushProfile.objects.filter(pk=member.pk).values().get()

        resp = self._log(member, "reached")

        self.assertRedirects(resp, reverse("crush_lu:coach_luxid_unmet"))
        attempt = CallAttempt.objects.get(profile=member)
        self.assertEqual(attempt.result, "success")
        self.assertEqual(attempt.coach, self.coach)
        self.assertEqual(attempt.logged_by, self.coach_user)
        self.assertEqual(
            self.CrushProfile.objects.filter(pk=member.pk).values().get(), before
        )
        self.assertEqual(self._listed(), [])

    def test_other_outcomes_are_logged_and_keep_the_member_listed(self):
        for outcome, result in (
            ("no_answer", "failed"),
            ("sms_sent", "sms_sent"),
            ("whatsapp_sent", "whatsapp_sent"),
        ):
            with self.subTest(outcome=outcome):
                member = self._member(outcome.title().replace("_", ""))
                self._log(member, outcome)
                self.assertEqual(CallAttempt.objects.get(profile=member).result, result)
                self.assertIn(member.display_name, self._listed())

    def test_unknown_outcome_is_refused(self):
        member = self._member("Odd")
        self.assertEqual(self._log(member, "married").status_code, 400)
        self.assertFalse(CallAttempt.objects.exists())

    def test_logging_someone_already_reached_writes_nothing(self):
        member = self._member("Twice")
        CallAttempt.objects.create(
            profile=member, result="success", coach=self.other_coach
        )
        resp = self.client.post(
            reverse("crush_lu:coach_luxid_log_contact", args=[member.pk]),
            {"outcome": "no_answer"},
            follow=True,
        )
        self.assertContains(resp, "no longer on the list")
        self.assertEqual(CallAttempt.objects.count(), 1)

    def test_an_unverified_member_cannot_be_logged_here(self):
        pending = self._profile(
            "pending@example.com",
            phone_verified=True,
            phone_number="+352691000000",
        )
        self._log(pending, "reached")
        self.assertFalse(CallAttempt.objects.exists())

    def test_returns_to_the_same_view_but_never_to_another_address(self):
        member = self._member("Back")
        resp = self._log(
            member,
            "no_answer",
            next="https://evil.example/x?show=new&q=ba&page=2&other=1",
        )
        self.assertEqual(
            resp["Location"],
            reverse("crush_lu:coach_luxid_unmet") + "?q=ba&show=new&page=2",
        )

    def test_get_does_not_log(self):
        member = self._member("Prefetch")
        resp = self.client.get(
            reverse("crush_lu:coach_luxid_log_contact", args=[member.pk])
        )
        self.assertEqual(resp.status_code, 405)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class VerifyHubCardTests(LuxidUnmetBase):
    def test_card_counts_the_list_and_links_to_it(self):
        self._member("New", days_ago=3)
        self._member("Old", days_ago=60)

        resp = self.client.get(reverse("crush_lu:coach_verify_hub"))

        self.assertContains(resp, 'data-verify-card="luxid-unmet"')
        self.assertContains(resp, reverse("crush_lu:coach_luxid_unmet"))
        self.assertEqual(resp.context["luxid_unmet_count"], 2)
        self.assertEqual(resp.context["luxid_unmet_new"], 1)
        # They are verified: the call lists stay as they were.
        self.assertEqual(resp.context["call_count"], 0)
        self.assertEqual(resp.context["new_signup_count"], 0)
