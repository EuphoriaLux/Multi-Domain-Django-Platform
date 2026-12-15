"""
Tests for the LuxID auto-approval flow.

Covers:
  - auto_approve_profile_on_luxid_connect signal: happy path + each guard
  - Adapter get_connect_redirect_url: pending/session-flag/no-pending branches
  - profile_submitted view: LuxID CTA context injection
  - update_crush_profile_from_luxid: authoritative DOB/gender overwrite
"""

from datetime import date, timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.test import Client, RequestFactory, TestCase, override_settings
from django.utils import timezone

from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import social_account_added

from crush_lu.models import CrushProfile
from crush_lu.models.profiles import ProfileSubmission, UserDataConsent
from crush_lu import signals as crush_signals

User = get_user_model()

CRUSH_LU_URL_SETTINGS = {"ROOT_URLCONF": "azureproject.urls_crush"}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_request(host="crush.lu"):
    """RequestFactory GET with session and messages support."""
    factory = RequestFactory()
    request = factory.get("/", HTTP_HOST=host)
    request.session = SessionStore()
    messages_storage = FallbackStorage(request)
    request._messages = messages_storage
    return request


def _make_sociallogin(user, provider="luxid"):
    """Minimal sociallogin-like object that the signal reads."""
    account = MagicMock()
    account.provider = provider
    sl = MagicMock()
    sl.user = user
    sl.account = account
    return sl


def _make_user_with_pending_profile(gender="M", dob=None):
    """Create a user + unapproved CrushProfile + pending ProfileSubmission."""
    user = User.objects.create_user(
        username=f"luxid_{User.objects.count()}@example.com",
        email=f"luxid_{User.objects.count()}@example.com",
        password="pass123",
    )
    profile = CrushProfile.objects.create(
        user=user,
        date_of_birth=dob or date(1993, 3, 15),
        gender=gender,
        location="Luxembourg City",
        is_approved=False,
        verification_status="pending",  # submitted, awaiting LuxId/paid coach
        is_active=True,
    )
    submission = ProfileSubmission.objects.create(profile=profile, status="pending")
    return user, profile, submission


# ---------------------------------------------------------------------------
# Signal tests
# ---------------------------------------------------------------------------


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestAutoApproveSignalHappyPath(TestCase):
    """Signal correctly approves a pending profile on genuine LuxID connect."""

    def setUp(self):
        # Guarantee thread-local is unset from any previous test.
        crush_signals._thread_local.is_crush_luxid_login = True

        self.user, self.profile, self.submission = _make_user_with_pending_profile()
        self.request = _make_request(host="crush.lu")

    def tearDown(self):
        crush_signals._thread_local.is_crush_luxid_login = False

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_submission_and_profile_approved(self, mock_notify, mock_reward):
        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )

        self.submission.refresh_from_db()
        self.profile.refresh_from_db()

        self.assertEqual(self.submission.status, "approved")
        self.assertIsNotNone(self.submission.reviewed_at)
        self.assertTrue(self.profile.is_approved)
        self.assertIsNotNone(self.profile.approved_at)

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_review_call_completed_set(self, mock_notify, mock_reward):
        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self.submission.refresh_from_db()
        self.assertTrue(self.submission.review_call_completed)

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_coach_notes_written(self, mock_notify, mock_reward):
        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self.submission.refresh_from_db()
        self.assertIn(
            "Auto-approved via LuxID identity verification", self.submission.coach_notes
        )

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_coach_notes_appended_not_overwritten(self, mock_notify, mock_reward):
        self.submission.coach_notes = "Existing coach note"
        self.submission.save(update_fields=["coach_notes"])

        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self.submission.refresh_from_db()
        self.assertIn("Existing coach note", self.submission.coach_notes)
        self.assertIn(
            "Auto-approved via LuxID identity verification", self.submission.coach_notes
        )

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_session_flag_set_for_redirect(self, mock_notify, mock_reward):
        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self.assertTrue(self.request.session.get("luxid_just_auto_approved"))

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_reward_called(self, mock_notify, mock_reward):
        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        mock_reward.assert_called_once_with(self.profile)

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_notification_called(self, mock_notify, mock_reward):
        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        mock_notify.assert_called_once_with(
            user=self.user,
            profile=self.profile,
            coach_notes=None,
            request=self.request,
        )

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_openid_connect_provider_also_triggers(self, mock_notify, mock_reward):
        """Generic openid_connect provider also triggers if thread-local is set."""
        sl = _make_sociallogin(self.user, provider="openid_connect")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.is_approved)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestAutoApproveSignalGuards(TestCase):
    """Each guard in the signal must independently block approval."""

    def setUp(self):
        self.request = _make_request(host="crush.lu")

    def tearDown(self):
        crush_signals._thread_local.is_crush_luxid_login = False

    def _assert_not_approved(self, submission):
        submission.refresh_from_db()
        self.assertEqual(submission.status, "pending")

    def test_guard_wrong_provider_skips(self):
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        sl = _make_sociallogin(user, provider="google")  # wrong provider
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self._assert_not_approved(submission)

    def test_guard_thread_local_false_skips(self):
        crush_signals._thread_local.is_crush_luxid_login = False
        user, profile, submission = _make_user_with_pending_profile()
        sl = _make_sociallogin(user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self._assert_not_approved(submission)

    def test_guard_non_crush_domain_skips(self):
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        request = _make_request(host="power-up.lu")
        sl = _make_sociallogin(user, provider="luxid")
        social_account_added.send(sender=SocialAccount, request=request, sociallogin=sl)
        self._assert_not_approved(submission)

    def test_guard_user_without_profile_skips(self):
        crush_signals._thread_local.is_crush_luxid_login = True
        user = User.objects.create_user(
            username="noprofile@example.com",
            email="noprofile@example.com",
            password="pass123",
        )
        sl = _make_sociallogin(user, provider="luxid")
        # Should not raise, just silently skip
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        self.assertFalse(CrushProfile.objects.filter(user=user).exists())

    def test_guard_already_approved_profile_skips(self):
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        profile.is_approved = True
        profile.approved_at = timezone.now()
        profile.save(update_fields=["is_approved", "approved_at"])
        submission.status = "approved"
        submission.save(update_fields=["status"])

        sl = _make_sociallogin(user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        # No change (was already approved)
        submission.refresh_from_db()
        self.assertEqual(submission.status, "approved")
        self.assertEqual(submission.coach_notes, "")  # not modified

    def test_already_verified_profile_keeps_method_and_gets_message(self):
        """A coach/admin-verified member linking LuxID keeps their original
        verification_method (it records the FIRST path) — but gets a success
        message confirming Crush Connect catalogue eligibility."""
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        profile.verification_status = "verified"
        profile.verification_method = "coach_event"
        profile.is_approved = True
        profile.save(
            update_fields=["verification_status", "verification_method", "is_approved"]
        )

        sl = _make_sociallogin(user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )

        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "verified")
        self.assertEqual(profile.verification_method, "coach_event")
        stored = [str(m) for m in self.request._messages]
        self.assertTrue(
            any("LuxID" in m for m in stored),
            f"Expected a LuxID confirmation message, got: {stored}",
        )

    def test_guard_incomplete_profile_skips(self):
        """An incomplete profile (never submitted) must not be verified just
        by connecting LuxID — it has to go through submission first."""
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        profile.verification_status = "incomplete"
        profile.save(update_fields=["verification_status"])

        with patch("crush_lu.notification_service.notify_profile_approved"):
            sl = _make_sociallogin(user, provider="luxid")
            social_account_added.send(
                sender=SocialAccount, request=self.request, sociallogin=sl
            )
        profile.refresh_from_db()
        self.assertFalse(profile.is_approved)
        self.assertEqual(profile.verification_status, "incomplete")

    def test_guard_rejected_profile_skips(self):
        """A rejected profile must not be able to self-clear by connecting
        LuxID."""
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        profile.verification_status = "rejected"
        profile.save(update_fields=["verification_status"])

        sl = _make_sociallogin(user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )
        profile.refresh_from_db()
        self.assertFalse(profile.is_approved)
        self.assertEqual(profile.verification_status, "rejected")

    def test_no_pending_submission_verifies_directly(self):
        """LuxId now verifies the profile directly even with no pending submission.
        Coach review is a paid feature — LuxId verification is independent."""
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        submission.status = "rejected"
        submission.save(update_fields=["status"])

        with patch("crush_lu.notification_service.notify_profile_approved"):
            sl = _make_sociallogin(user, provider="luxid")
            social_account_added.send(
                sender=SocialAccount, request=self.request, sociallogin=sl
            )
        profile.refresh_from_db()
        self.assertTrue(profile.is_approved)
        self.assertEqual(profile.verification_status, "verified")

    def test_reward_failure_does_not_abort_approval(self):
        """Reward errors are swallowed; the approval DB writes must persist."""
        crush_signals._thread_local.is_crush_luxid_login = True
        user, profile, submission = _make_user_with_pending_profile()
        sl = _make_sociallogin(user, provider="luxid")

        with patch(
            "crush_lu.referrals.check_and_apply_profile_approved_reward",
            side_effect=Exception("reward service down"),
        ):
            with patch("crush_lu.notification_service.notify_profile_approved"):
                social_account_added.send(
                    sender=SocialAccount, request=self.request, sociallogin=sl
                )

        submission.refresh_from_db()
        self.assertEqual(submission.status, "approved")


# ---------------------------------------------------------------------------
# Adapter redirect tests
# ---------------------------------------------------------------------------


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestGetConnectRedirectUrl(TestCase):
    """get_connect_redirect_url routes correctly for LuxID connections."""

    def setUp(self):
        self.user, self.profile, self.submission = _make_user_with_pending_profile()
        self.adapter = _make_adapter()

    def test_pending_submission_redirects_to_profile_submitted(self):
        request = _make_request(host="crush.lu")
        sa = _make_social_account(self.user, provider="luxid")
        url = self.adapter.get_connect_redirect_url(request, sa)
        self.assertEqual(url, "/id/verify/")

    def test_session_flag_redirects_to_profile_submitted_when_no_pending(self):
        """Session flag (set by signal) redirects even after submission is approved."""
        self.submission.status = "approved"
        self.submission.save(update_fields=["status"])

        request = _make_request(host="crush.lu")
        request.session["luxid_just_auto_approved"] = True
        sa = _make_social_account(self.user, provider="luxid")

        url = self.adapter.get_connect_redirect_url(request, sa)
        self.assertEqual(url, "/id/verify/")

    def test_session_flag_is_consumed_after_redirect(self):
        """Pop() ensures the flag is one-shot."""
        self.submission.status = "approved"
        self.submission.save(update_fields=["status"])

        request = _make_request(host="crush.lu")
        request.session["luxid_just_auto_approved"] = True
        sa = _make_social_account(self.user, provider="luxid")

        self.adapter.get_connect_redirect_url(request, sa)
        self.assertNotIn("luxid_just_auto_approved", request.session)

    def test_no_pending_no_flag_falls_through_to_settings(self):
        self.submission.status = "approved"
        self.submission.save(update_fields=["status"])

        request = _make_request(host="crush.lu")
        sa = _make_social_account(self.user, provider="luxid")

        url = self.adapter.get_connect_redirect_url(request, sa)
        self.assertEqual(url, "/id/account/?sub=settings")

    def test_non_luxid_provider_goes_to_settings(self):
        request = _make_request(host="crush.lu")
        sa = _make_social_account(self.user, provider="google")
        url = self.adapter.get_connect_redirect_url(request, sa)
        self.assertEqual(url, "/id/account/?sub=settings")

    def test_non_crush_domain_does_not_go_to_profile_submitted(self):
        """Non-crush domains fall through to allauth's default connections page."""
        request = _make_request(host="power-up.lu")
        sa = _make_social_account(self.user, provider="luxid")
        url = self.adapter.get_connect_redirect_url(request, sa)
        self.assertNotEqual(url, "/id/verify/")

    def test_crush_subdomain_redirects_to_profile_submitted(self):
        """*.crush.lu subdomains are treated as crush domains."""
        request = _make_request(host="test.crush.lu")
        sa = _make_social_account(self.user, provider="luxid")
        url = self.adapter.get_connect_redirect_url(request, sa)
        self.assertEqual(url, "/id/verify/")

    def test_mid_onboarding_no_submission_redirects_to_onboarding(self):
        """Connecting LuxID during Step 2 (before submission) routes back to onboarding."""
        self.submission.delete()  # simulate pre-submission state

        request = _make_request(host="crush.lu")
        sa = _make_social_account(self.user, provider="luxid")
        url = self.adapter.get_connect_redirect_url(request, sa)
        self.assertIn("/onboarding/", url)


def _make_adapter():
    from azureproject.adapters import MultiDomainSocialAccountAdapter

    return MultiDomainSocialAccountAdapter()


def _make_social_account(user, provider="luxid"):
    sa = SocialAccount(user=user, provider=provider, uid="fake-uid")
    sa.save()
    return sa


# ---------------------------------------------------------------------------
# View context tests: LuxID CTA on profile_submitted
# ---------------------------------------------------------------------------


class _SiteMixin:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Site.objects.get_or_create(
            id=1, defaults={"domain": "testserver", "name": "Test Server"}
        )


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestProfileSubmittedLuxidContext(_SiteMixin, TestCase):
    """profile_submitted view injects LuxID CTA context correctly."""

    def setUp(self):
        self.client = Client()
        self.user, self.profile, self.submission = _make_user_with_pending_profile()
        UserDataConsent.objects.update_or_create(
            user=self.user,
            defaults={"crushlu_consent_given": True},
        )
        self.client.force_login(self.user)

    def _get_profile_submitted(self):
        return self.client.get("/en/id/verify/", HTTP_HOST="crush.lu")

    def test_no_luxid_configured_no_cta(self):
        """When no LuxID SocialApp is configured, luxid_connect_url is None."""
        response = self._get_profile_submitted()
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["luxid_connect_url"])

    def test_already_has_luxid_account_redirects_to_dashboard(self):
        """User with existing LuxID account is verified immediately and redirected to dashboard."""
        from allauth.socialaccount.models import SocialApp

        site = Site.objects.get_current()
        app = SocialApp.objects.create(
            provider="luxid", name="LuxID", client_id="test", secret="test"
        )
        app.sites.add(site)
        SocialAccount.objects.create(user=self.user, provider="luxid", uid="lux-123")

        with patch("crush_lu.notification_service.notify_profile_approved"):
            response = self._get_profile_submitted()

        # Verified immediately → redirect to dashboard
        self.assertEqual(response.status_code, 302)
        self.assertIn("dashboard", response["Location"])

    def test_rejected_profile_with_luxid_not_verified(self):
        """A rejected profile must not self-clear by loading the status page,
        even with a LuxID account connected (lazy fix-up is pending-only)."""
        from allauth.socialaccount.models import SocialApp

        site = Site.objects.get_current()
        app = SocialApp.objects.create(
            provider="luxid", name="LuxID", client_id="test", secret="test"
        )
        app.sites.add(site)
        SocialAccount.objects.create(user=self.user, provider="luxid", uid="lux-123")

        self.profile.verification_status = "rejected"
        self.profile.save(update_fields=["verification_status"])

        with patch("crush_lu.notification_service.notify_profile_approved"):
            response = self._get_profile_submitted()

        self.profile.refresh_from_db()
        self.assertFalse(self.profile.is_approved)
        self.assertEqual(self.profile.verification_status, "rejected")
        # Not redirected to the dashboard (would only happen on verification).
        if response.status_code == 302:
            self.assertNotIn("dashboard", response["Location"])

    def test_lazy_fixup_failure_does_not_break_page(self):
        """If the direct-verify call blows up, the status page must still
        render (200) and the profile stays pending — the failure is logged
        instead of silently swallowed or 500ing."""
        from allauth.socialaccount.models import SocialApp

        site = Site.objects.get_current()
        app = SocialApp.objects.create(
            provider="luxid", name="LuxID", client_id="test", secret="test"
        )
        app.sites.add(site)
        SocialAccount.objects.create(user=self.user, provider="luxid", uid="lux-123")

        with patch(
            "crush_lu.signals._execute_luxid_direct_verify",
            side_effect=Exception("verify service down"),
        ):
            with self.assertLogs("crush_lu.views", level="ERROR"):
                response = self._get_profile_submitted()

        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")

    def test_luxid_through_an_oidc_app_bound_to_another_site_counts(self):
        """The fix-up keys on `has_luxid_connected`, like the Connect gate and
        the coach page, so a LuxID token from the generic OIDC provider counts
        even when that app is not bound to the request's Site."""
        _link_luxid_through_oidc_app(self.user)

        with patch("crush_lu.notification_service.notify_profile_approved"):
            response = self._get_profile_submitted()

        self.assertEqual(response.status_code, 302)
        self.assertIn("dashboard", response["Location"])
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_method, "luxid")

    def test_approved_submission_no_cta(self):
        """CTA is only shown for pending submissions."""
        self.submission.status = "approved"
        self.submission.save(update_fields=["status"])

        response = self._get_profile_submitted()
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["luxid_connect_url"])

    def test_approved_submission_shows_stepper_step_7(self):
        """Approved submissions render stepper at step 7, not 5."""
        self.submission.status = "approved"
        self.submission.save(update_fields=["status"])

        response = self._get_profile_submitted()
        self.assertEqual(response.status_code, 200)
        stepper = response.context.get("stepper_steps", [])
        # current step should be 7
        current_steps = [s for s in stepper if s.get("is_current")]
        if current_steps:
            self.assertEqual(current_steps[0].get("step"), 7)

    def test_pending_submission_shows_stepper_step_5(self):
        """Pending submissions render stepper at step 5."""
        response = self._get_profile_submitted()
        self.assertEqual(response.status_code, 200)
        stepper = response.context.get("stepper_steps", [])
        current_steps = [s for s in stepper if s.get("is_current")]
        if current_steps:
            self.assertEqual(current_steps[0].get("step"), 5)


def _link_luxid_through_oidc_app(user):
    """LuxID through the generic openid_connect provider, on an app bound to
    no Site: only the token's app identifies the account as LuxID."""
    from allauth.socialaccount.models import SocialApp, SocialToken

    app = SocialApp.objects.create(
        provider="openid_connect",
        provider_id="luxid",
        name="LuxID (OIDC)",
        client_id="test",
        secret="test",
    )
    account = SocialAccount.objects.create(
        user=user, provider="openid_connect", uid="oidc-lux-1"
    )
    SocialToken.objects.create(app=app, account=account, token="token")


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestDashboardLuxidLazyFixup(_SiteMixin, TestCase):
    """The dashboard runs the same lazy fix-up as /id/verify/.

    It is the page a pending member lands on after logging in, so a member
    whose LuxID link never verified them used to stay pending until they
    happened to open the status page.
    """

    def setUp(self):
        self.client = Client()
        self.user, self.profile, self.submission = _make_user_with_pending_profile()
        UserDataConsent.objects.update_or_create(
            user=self.user,
            defaults={"crushlu_consent_given": True},
        )
        self.client.force_login(self.user)

    def _get_dashboard(self):
        return self.client.get("/en/dashboard/", HTTP_HOST="crush.lu")

    def _link_luxid(self):
        SocialAccount.objects.create(user=self.user, provider="luxid", uid="lux-123")

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_pending_member_with_luxid_is_verified(self, mock_notify, mock_reward):
        self._link_luxid()

        response = self._get_dashboard()

        self.assertEqual(response.status_code, 302)
        self.assertIn("dashboard", response["Location"])
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "verified")
        self.assertEqual(self.profile.verification_method, "luxid")
        self.assertTrue(self.profile.is_approved)
        self.assertIsNotNone(self.profile.approved_at)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, "approved")
        mock_notify.assert_called_once()
        mock_reward.assert_called_once()

        # The redirect lands on the verified dashboard, with no second pass.
        self.assertEqual(self._get_dashboard().status_code, 200)
        mock_notify.assert_called_once()

    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_luxid_through_an_oidc_app_bound_to_another_site_counts(self, mock_notify):
        _link_luxid_through_oidc_app(self.user)

        response = self._get_dashboard()

        self.assertEqual(response.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "verified")

    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_only_pending_members_qualify(self, mock_notify):
        """An incomplete member submits first; a rejected one must not
        self-clear by reloading the dashboard."""
        self._link_luxid()
        for status in ("incomplete", "rejected"):
            with self.subTest(status=status):
                CrushProfile.objects.filter(pk=self.profile.pk).update(
                    verification_status=status
                )
                self._get_dashboard()
                self.profile.refresh_from_db()
                self.assertEqual(self.profile.verification_status, status)
                self.assertFalse(self.profile.is_approved)
        mock_notify.assert_not_called()

    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_pending_member_without_luxid_stays_pending(self, mock_notify):
        response = self._get_dashboard()

        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")
        mock_notify.assert_not_called()

    def test_fixup_failure_is_logged_and_the_dashboard_still_renders(self):
        self._link_luxid()

        with patch(
            "crush_lu.signals._execute_luxid_direct_verify",
            side_effect=Exception("verify service down"),
        ):
            with self.assertLogs("crush_lu.views", level="ERROR"):
                response = self._get_dashboard()

        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")

    def test_link_lookup_failure_is_logged_not_raised(self):
        """The link lookup reads the allauth tables; a failure there must cost
        the fix-up, not the page."""
        from unittest.mock import PropertyMock

        from django.db import DatabaseError

        from crush_lu.views import _verify_pending_luxid_member

        request = _make_request()
        request.user = self.user

        with patch.object(
            CrushProfile,
            "has_luxid_connected",
            new_callable=PropertyMock,
            side_effect=DatabaseError("socialaccount unavailable"),
        ):
            with self.assertLogs("crush_lu.views", level="ERROR"):
                verified = _verify_pending_luxid_member(
                    request, self.profile, self.submission
                )

        self.assertFalse(verified)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")


# ---------------------------------------------------------------------------
# DOB / gender authoritative overwrite tests
# ---------------------------------------------------------------------------


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestLuxidProfileDataOverwrite(TestCase):
    """update_crush_profile_from_luxid overwrites DOB/gender for luxid provider,
    until the profile is approved."""

    def setUp(self):
        crush_signals._thread_local.is_crush_luxid_login = False

    def tearDown(self):
        crush_signals._thread_local.is_crush_luxid_login = False

    def _run_pre_social_login(self, user, claims, provider="luxid", host="crush.lu"):
        from allauth.socialaccount.signals import pre_social_login

        account = MagicMock()
        account.provider = provider
        account.extra_data = claims
        sl = MagicMock()
        sl.user = user
        sl.account = account
        sl.token = MagicMock()
        sl.token.token = "fake-token"
        # Build sociallogin.account.extra_data used by the signal
        request = _make_request(host=host)
        pre_social_login.send(sender=SocialAccount, request=request, sociallogin=sl)
        return request

    def test_luxid_provider_overwrites_existing_dob(self):
        user, profile, _ = _make_user_with_pending_profile(dob=date(1990, 1, 1))
        self.assertEqual(profile.date_of_birth, date(1990, 1, 1))

        # Simulate pre_social_login with a different DOB from LuxID
        self._run_pre_social_login(
            user,
            claims={"birthdate": "1993-03-15"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1993, 3, 15))

    def test_openid_connect_provider_does_not_overwrite_existing_dob(self):
        user, profile, _ = _make_user_with_pending_profile(dob=date(1990, 1, 1))

        self._run_pre_social_login(
            user,
            claims={"birthdate": "1993-03-15"},
            provider="openid_connect",
        )
        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1990, 1, 1))

    def test_luxid_locale_fills_in_an_unanswered_language(self):
        """Unchanged behaviour: nobody has answered, so the claim is the best
        evidence available and still wins."""
        user, profile, _ = _make_user_with_pending_profile()
        self.assertEqual(profile.preferred_language, "en")
        self.assertFalse(profile.language_explicitly_set)

        self._run_pre_social_login(user, claims={"locale": "fr-LU"})

        profile.refresh_from_db()
        self.assertEqual(profile.preferred_language, "fr")

    def test_luxid_locale_does_not_overwrite_an_answered_english(self):
        """The reason this guard needed the flag rather than == "en".

        A member who picked English stores exactly what an untouched profile
        stores, so the old value-only guard could not see the difference and
        overwrote them from their LuxID locale. That lost the preference and
        defeated the flag downstream too: get_onscreen_language reads a stored
        de/fr as self-evidently chosen and never consults the flag again.
        """
        user, profile, _ = _make_user_with_pending_profile()
        profile.language_explicitly_set = True
        profile.save(update_fields=["language_explicitly_set"])

        self._run_pre_social_login(user, claims={"locale": "fr-LU"})

        profile.refresh_from_db()
        self.assertEqual(profile.preferred_language, "en")
        self.assertTrue(profile.language_explicitly_set)

    def test_luxid_locale_reads_the_flag_from_the_row_not_a_stale_instance(self):
        """The interleaving raised in review.

        The handler decides from a profile it loaded earlier in the request. If
        a language switch commits en/True after that load, the guard reads the
        stale False, passes honestly, and the save — which names
        preferred_language in update_fields — leaves the row on fr/True: the
        explicit English gone despite the guard. Reading both columns back
        inside the transaction is what fixes it, and in production the FOR
        UPDATE also blocks that switch until the handler commits (SQLite has
        `has_select_for_update = False`, so only the re-read is exercised here).

        The stale instance is handed to the handler directly, which is a more
        faithful model of the race than trying to time two threads.
        """
        user, profile, _ = _make_user_with_pending_profile()
        stale = CrushProfile.objects.get(pk=profile.pk)
        self.assertFalse(stale.language_explicitly_set, "precondition")

        # The switch commits after the handler already holds `stale`.
        CrushProfile.objects.filter(pk=profile.pk).update(
            preferred_language="en", language_explicitly_set=True
        )

        with patch.object(CrushProfile.objects, "get", return_value=stale):
            self._run_pre_social_login(user, claims={"locale": "fr-LU"})

        profile.refresh_from_db()
        self.assertEqual(profile.preferred_language, "en")
        self.assertTrue(profile.language_explicitly_set)

    def test_luxid_locale_does_not_overwrite_a_language_inferred_at_signup(self):
        """The half of the old guard the flag does NOT replace.

        Signup seeds preferred_language from request.LANGUAGE_CODE, leaving the
        flag False. Gating on the flag alone would newly clobber that inferred
        value, so == "en" has to stay in the condition beside it.
        """
        user, profile, _ = _make_user_with_pending_profile()
        profile.preferred_language = "fr"
        profile.save(update_fields=["preferred_language"])

        self._run_pre_social_login(user, claims={"locale": "de-LU"})

        profile.refresh_from_db()
        self.assertEqual(profile.preferred_language, "fr")

    def test_luxid_provider_overwrites_existing_gender(self):
        user, profile, _ = _make_user_with_pending_profile(gender="M")

        self._run_pre_social_login(
            user,
            claims={"gender": "female"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertEqual(profile.gender, "F")

    def test_luxid_maps_diverse_to_nb(self):
        user, profile, _ = _make_user_with_pending_profile(gender="M")

        self._run_pre_social_login(
            user,
            claims={"gender": "diverse"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertEqual(profile.gender, "NB")

    def test_luxid_maps_divers_french_to_nb(self):
        user, profile, _ = _make_user_with_pending_profile(gender="M")

        self._run_pre_social_login(
            user,
            claims={"gender": "divers"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertEqual(profile.gender, "NB")

    def test_empty_gender_claim_leaves_profile_unchanged(self):
        """LuxID sends no gender claim when user opts out — profile must not change."""
        user, profile, _ = _make_user_with_pending_profile(gender="F")

        self._run_pre_social_login(
            user,
            claims={"gender": ""},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertEqual(profile.gender, "F")

    # --- phone verification via LuxID -------------------------------------

    def test_same_number_unverified_gets_verified(self):
        """A user who typed their number but abandoned the SMS OTP, then
        connected LuxID releasing the SAME number, must end up verified —
        LuxID confirming the number IS the verification."""
        user, profile, _ = _make_user_with_pending_profile()
        profile.phone_number = "+352621123456"
        profile.save(update_fields=["phone_number"])
        self.assertFalse(profile.phone_verified)

        self._run_pre_social_login(
            user,
            claims={"phone_number": "+352621123456"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertTrue(profile.phone_verified)
        self.assertIsNotNone(profile.phone_verified_at)
        self.assertEqual(profile.phone_number, "+352621123456")

    def test_same_number_already_verified_left_untouched(self):
        """An already-verified matching number must not be re-stamped."""
        user, profile, _ = _make_user_with_pending_profile()
        verified_at = timezone.now() - timedelta(days=30)
        profile.phone_number = "+352621123456"
        profile.phone_verified = True
        profile.phone_verified_at = verified_at
        profile.save(
            update_fields=["phone_number", "phone_verified", "phone_verified_at"]
        )

        self._run_pre_social_login(
            user,
            claims={"phone_number": "+352621123456"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertTrue(profile.phone_verified)
        self.assertEqual(profile.phone_verified_at, verified_at)

    def test_different_number_overwrites_and_verifies(self):
        """LuxID is the stronger trust anchor — its number replaces whatever
        was stored and arrives verified."""
        user, profile, _ = _make_user_with_pending_profile()
        profile.phone_number = "+352621000000"
        profile.save(update_fields=["phone_number"])

        self._run_pre_social_login(
            user,
            claims={"phone_number": "+352621999999"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertEqual(profile.phone_number, "+352621999999")
        self.assertTrue(profile.phone_verified)

    def test_number_owned_by_other_profile_is_skipped(self):
        """A LuxID number already on another account must not be claimed
        (the partial-unique constraint on phone_number would be violated)."""
        other_user, other_profile, _ = _make_user_with_pending_profile()
        other_profile.phone_number = "+352621123456"
        other_profile.phone_verified = True
        other_profile.save(update_fields=["phone_number", "phone_verified"])

        user, profile, _ = _make_user_with_pending_profile()

        self._run_pre_social_login(
            user,
            claims={"phone_number": "+352621123456"},
            provider="luxid",
        )
        profile.refresh_from_db()
        self.assertFalse(profile.phone_verified)
        self.assertEqual(profile.phone_number, "")

    # --- once the profile is approved --------------------------------------
    #
    # Gender and date of birth are locked for the member from approval on
    # (CrushProfileForm, the wizard's step 1 endpoint). LuxID's values are the
    # member's own entries in their LuxID account, so a sign-in must not be
    # the way around that lock.

    def _approve(self, profile):
        CrushProfile.objects.filter(pk=profile.pk).update(
            is_approved=True,
            approved_at=timezone.now(),
            verification_status="verified",
            verification_method="luxid",
        )
        profile.refresh_from_db()

    def test_luxid_does_not_change_the_birth_date_of_an_approved_profile(self):
        user, profile, _ = _make_user_with_pending_profile(dob=date(1981, 6, 2))
        self._approve(profile)

        with self.assertLogs("crush_lu.signals", level="WARNING") as logs:
            self._run_pre_social_login(
                user, claims={"birthdate": "1993-03-15"}, provider="luxid"
            )

        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1981, 6, 2))
        kept = [line for line in logs.output if "Date of birth differs" in line]
        self.assertEqual(len(kept), 1)
        self.assertIn(f"pk={profile.pk}", kept[0])
        # The line names the profile, never a date.
        self.assertNotIn("1993", kept[0])
        self.assertNotIn("1981", kept[0])

    def test_a_wrong_luxid_date_does_not_make_an_approved_member_a_newborn(self):
        """What production holds: a LuxID birth date that says 0 years old."""
        user, profile, _ = _make_user_with_pending_profile(dob=date(1981, 6, 2))
        self._approve(profile)
        this_year = timezone.now().date().replace(month=1, day=1)

        self._run_pre_social_login(
            user, claims={"birthdate": this_year.isoformat()}, provider="luxid"
        )

        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1981, 6, 2))
        self.assertEqual(profile.verification_status, "verified")

    def test_luxid_does_not_change_the_gender_of_an_approved_profile(self):
        user, profile, _ = _make_user_with_pending_profile(gender="M")
        self._approve(profile)

        with self.assertLogs("crush_lu.signals", level="WARNING") as logs:
            self._run_pre_social_login(
                user, claims={"gender": "female"}, provider="luxid"
            )

        profile.refresh_from_db()
        self.assertEqual(profile.gender, "M")
        self.assertEqual(
            len([line for line in logs.output if "Gender differs" in line]), 1
        )

    def test_luxid_still_fills_what_an_approved_profile_never_had(self):
        """A door-verified guest can be approved without either value."""
        user, profile, _ = _make_user_with_pending_profile()
        CrushProfile.objects.filter(pk=profile.pk).update(date_of_birth=None, gender="")
        self._approve(profile)

        self._run_pre_social_login(
            user,
            claims={"birthdate": "1993-03-15", "gender": "female"},
            provider="luxid",
        )

        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1993, 3, 15))
        self.assertEqual(profile.gender, "F")

    def test_values_that_match_an_approved_profile_say_nothing(self):
        user, profile, _ = _make_user_with_pending_profile(
            gender="F", dob=date(1993, 3, 15)
        )
        self._approve(profile)

        with self.assertNoLogs("crush_lu.signals", level="WARNING"):
            self._run_pre_social_login(
                user,
                claims={"birthdate": "1993-03-15", "gender": "female"},
                provider="luxid",
            )

        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1993, 3, 15))
        self.assertEqual(profile.gender, "F")

    def test_the_other_luxid_values_still_reach_an_approved_profile(self):
        """Only gender and date of birth are locked: the phone number LuxID
        proved still replaces the stored one in the same sign-in."""
        user, profile, _ = _make_user_with_pending_profile(dob=date(1981, 6, 2))
        profile.phone_number = "+352621000000"
        profile.save(update_fields=["phone_number"])
        self._approve(profile)

        self._run_pre_social_login(
            user,
            claims={"birthdate": "1993-03-15", "phone_number": "+352621999999"},
            provider="luxid",
        )

        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1981, 6, 2))
        self.assertEqual(profile.phone_number, "+352621999999")
        self.assertTrue(profile.phone_verified)

    def test_a_profile_that_lost_its_approval_follows_luxid_again(self):
        """The lock is the member forms' lock: it holds while the profile is
        approved, so a rejected member's date is LuxID's again."""
        user, profile, _ = _make_user_with_pending_profile(dob=date(1981, 6, 2))
        CrushProfile.objects.filter(pk=profile.pk).update(
            is_approved=False, verification_status="rejected"
        )

        self._run_pre_social_login(
            user, claims={"birthdate": "1993-03-15"}, provider="luxid"
        )

        profile.refresh_from_db()
        self.assertEqual(profile.date_of_birth, date(1993, 3, 15))


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestAutoApproveExpiredLatestInvariant(TestCase):
    """When the newest submission is expired (pivot cleanup), LuxID connect
    verifies the profile directly but must not resurrect an older pending
    row to approved — the member is a self-serve case, not a legacy review."""

    def setUp(self):
        crush_signals._thread_local.is_crush_luxid_login = True
        self.user, self.profile, self.older_pending = _make_user_with_pending_profile()
        self.expired = ProfileSubmission.objects.create(
            profile=self.profile, status="expired"
        )
        self.request = _make_request(host="crush.lu")

    def tearDown(self):
        crush_signals._thread_local.is_crush_luxid_login = False

    @patch("crush_lu.referrals.check_and_apply_profile_approved_reward")
    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_profile_verified_but_older_pending_untouched(
        self, mock_notify, mock_reward
    ):
        sl = _make_sociallogin(self.user, provider="luxid")
        social_account_added.send(
            sender=SocialAccount, request=self.request, sociallogin=sl
        )

        self.profile.refresh_from_db()
        self.older_pending.refresh_from_db()
        self.expired.refresh_from_db()
        self.assertTrue(self.profile.is_approved)
        self.assertEqual(self.profile.verification_status, "verified")
        self.assertEqual(self.older_pending.status, "pending")
        self.assertIsNone(self.older_pending.reviewed_at)
        self.assertEqual(self.expired.status, "expired")


@override_settings(**CRUSH_LU_URL_SETTINGS)
class TestLuxidClaimRespectsAConcurrentReview(TestCase):
    """The LuxID claim re-checks `pending` in the database, not the caller's copy.

    Every caller decides on a `pending` it read earlier. A coach revision that
    commits in between moves the profile back to `incomplete` and the
    submission to `revision`; LuxID must not verify over it, nor save the
    submission it loaded back to `approved`.
    """

    def setUp(self):
        self.user, self.profile, self.submission = _make_user_with_pending_profile()

    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_revision_after_the_pending_check_wins(self, mock_notify):
        CrushProfile.objects.filter(pk=self.profile.pk).update(
            verification_status="incomplete"
        )
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(
            status="revision"
        )

        claimed = crush_signals._execute_luxid_direct_verify(
            self.user, self.profile, self.submission, None
        )

        self.assertFalse(claimed)
        self.profile.refresh_from_db()
        self.submission.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "incomplete")
        self.assertFalse(self.profile.is_approved)
        self.assertEqual(self.submission.status, "revision")
        mock_notify.assert_not_called()

    @patch("crush_lu.notification_service.notify_profile_approved")
    def test_submission_that_left_pending_is_not_approved(self, mock_notify):
        """The profile is still pending, so LuxID verifies it — but the
        submission the caller loaded has been closed out since, and stays so."""
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(status="expired")

        crush_signals._execute_luxid_direct_verify(
            self.user, self.profile, self.submission, None
        )

        self.profile.refresh_from_db()
        self.submission.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "verified")
        self.assertEqual(self.submission.status, "expired")
        self.assertEqual(self.submission.coach_notes, "")


@override_settings(**CRUSH_LU_URL_SETTINGS)
@patch("crush_lu.notification_service.notify_profile_approved")
class TestLuxidVerifySideEffects(TestCase):
    """What a LuxID verification leaves behind besides the profile row.

    The claim is a QuerySet.update(), so nothing hangs off post_save; each
    follow-up the coach panel makes has to be made explicitly here too.
    """

    def setUp(self):
        self.user, self.profile, self.submission = _make_user_with_pending_profile()

    def test_outlook_contact_is_resynced_after_the_claim(self, mock_notify):
        """The shared-mailbox contact reads `is_approved`; without the re-run
        it keeps showing the member as pending."""
        with patch("crush_lu.signals.sync_profile_to_outlook") as sync:
            crush_signals._execute_luxid_direct_verify(
                self.user, self.profile, self.submission, None
            )

        sync.assert_called_once()
        synced = sync.call_args.kwargs["instance"]
        self.assertEqual(synced.pk, self.profile.pk)
        self.assertTrue(synced.is_approved)

    def test_no_resync_when_the_claim_is_lost(self, mock_notify):
        CrushProfile.objects.filter(pk=self.profile.pk).update(
            verification_status="incomplete"
        )

        with patch("crush_lu.signals.sync_profile_to_outlook") as sync:
            crush_signals._execute_luxid_direct_verify(
                self.user, self.profile, self.submission, None
            )

        sync.assert_not_called()

    def test_future_booked_screening_call_is_released(self, mock_notify):
        """`coach_dashboard` and `coach_action_queue` list future booked slots
        whatever the submission's status, so one left booked keeps the coach
        chasing a member LuxID has just verified."""
        from crush_lu.models import CrushCoach, ScreeningSlot

        coach_user = User.objects.create_user(
            username="slotcoach@example.com",
            email="slotcoach@example.com",
            password="pass123",
        )
        coach = CrushCoach.objects.create(user=coach_user)
        start_at = timezone.now() + timedelta(days=1)
        slot = ScreeningSlot.objects.create(
            coach=coach,
            submission=self.submission,
            status="booked",
            start_at=start_at,
            end_at=start_at + timedelta(minutes=30),
        )
        past_start = timezone.now() - timedelta(days=1)
        past_slot = ScreeningSlot.objects.create(
            coach=coach,
            submission=self.submission,
            status="booked",
            start_at=past_start,
            end_at=past_start + timedelta(minutes=30),
        )

        crush_signals._execute_luxid_direct_verify(
            self.user, self.profile, self.submission, None
        )

        slot.refresh_from_db()
        self.assertEqual(slot.status, "cancelled")
        self.assertEqual(slot.cancelled_reason, "verified_by_luxid")
        # A slot in the past is history, not an appointment to release.
        past_slot.refresh_from_db()
        self.assertEqual(past_slot.status, "booked")

        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, "approved")
        self.assertIn(
            {"type": "booking_cancelled", "actor": f"user:{self.user.pk}"},
            [
                {"type": a["type"], "actor": a["actor"]}
                for a in self.submission.system_actions or []
            ],
        )
