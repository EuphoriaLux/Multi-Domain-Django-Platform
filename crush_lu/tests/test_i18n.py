"""
Internationalization (i18n) Tests for Crush.lu

Tests for the multi-language URL routing upgrade:
- Language-prefixed URLs (/en/, /de/, /fr/)
- Language-neutral API endpoints
- OAuth redirect URLs with language prefix
- Push notification URLs with user's preferred language
- SEO template tags (hreflang, canonical)
- Language switcher functionality
"""

from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase, Client, RequestFactory, override_settings
from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.utils import timezone
from django.contrib.sites.models import Site

from crush_lu.models.profiles import UserDataConsent

User = get_user_model()


class SiteTestMixin:
    """Mixin to handle Site framework setup for tests."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Site.objects.get_or_create(
            id=1, defaults={"domain": "crush.lu", "name": "Crush.lu"}
        )


# =============================================================================
# PART 1: URL ROUTING TESTS (CRITICAL)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class I18nURLRoutingTests(SiteTestMixin, TestCase):
    """Test URL routing with i18n language prefixes."""

    def setUp(self):
        self.client = Client()

    def test_root_redirects_to_language_prefix(self):
        """Test root URL redirects to default language (/en/)."""
        response = self.client.get("/", follow=False)
        # Should redirect to /en/ (default language)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.url.startswith("/en/"),
            f"Root should redirect to /en/, got {response.url}",
        )

    def test_english_home_accessible(self):
        """Test /en/ home page is accessible."""
        response = self.client.get("/en/")
        self.assertEqual(response.status_code, 200)

    def test_german_home_accessible(self):
        """Test /de/ home page is accessible."""
        response = self.client.get("/de/")
        self.assertEqual(response.status_code, 200)

    def test_french_home_accessible(self):
        """Test /fr/ home page is accessible."""
        response = self.client.get("/fr/")
        self.assertEqual(response.status_code, 200)

    def test_events_page_accessible_all_languages(self):
        """Test events page accessible in all languages."""
        for lang in ["en", "de", "fr"]:
            response = self.client.get(f"/{lang}/events/")
            self.assertEqual(
                response.status_code, 200, f"/{lang}/events/ should be accessible"
            )

    def test_about_page_accessible_all_languages(self):
        """Test about page accessible in all languages."""
        for lang in ["en", "de", "fr"]:
            response = self.client.get(f"/{lang}/about/")
            self.assertEqual(
                response.status_code, 200, f"/{lang}/about/ should be accessible"
            )

    def test_api_endpoints_language_neutral(self):
        """
        CRITICAL: Test API endpoints work WITHOUT language prefix.

        APIs are called from JavaScript with hardcoded paths.
        They must NOT be inside i18n_patterns.
        """
        api_endpoints = [
            "/api/auth/status/",
            "/api/phone/status/",
            "/api/push/vapid-public-key/",
        ]

        for endpoint in api_endpoints:
            response = self.client.get(endpoint)
            # Should not be 404 (may be 401/403 for auth-required)
            self.assertNotEqual(
                response.status_code,
                404,
                f"API endpoint {endpoint} should not 404 - it must be language-neutral",
            )

    def test_pwa_manifest_language_neutral(self):
        """
        CRITICAL: Test PWA manifest is accessible without language prefix.

        Browsers block redirected manifests.
        """
        response = self.client.get("/manifest.json")
        self.assertNotEqual(
            response.status_code,
            404,
            "manifest.json should be accessible without language prefix",
        )
        self.assertNotEqual(
            response.status_code,
            302,
            "manifest.json should NOT redirect (browsers block this)",
        )

    def test_service_worker_language_neutral(self):
        """
        CRITICAL: Test service worker is accessible without language prefix.

        Browsers block redirected service workers.
        """
        response = self.client.get("/sw-workbox.js")
        self.assertNotEqual(
            response.status_code,
            404,
            "sw-workbox.js should be accessible without language prefix",
        )
        self.assertNotEqual(
            response.status_code,
            302,
            "sw-workbox.js should NOT redirect (browsers block this)",
        )

    def test_robots_txt_language_neutral(self):
        """Test robots.txt is accessible without language prefix."""
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response.get("Content-Type", ""))

    def test_healthz_language_neutral(self):
        """Test health check endpoint is language-neutral."""
        response = self.client.get("/healthz/")
        self.assertEqual(response.status_code, 200)


# =============================================================================
# PART 2: OAUTH FLOW TESTS (CRITICAL)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class OAuthI18nTests(SiteTestMixin, TestCase):
    """Test OAuth redirects have language prefix."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username="oauth@test.com", email="oauth@test.com", password="testpass123"
        )
        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_consent_given=True
        )

    def _create_profile(self, user, preferred_language="en"):
        """Helper to create a CrushProfile for a user."""
        from crush_lu.models import CrushProfile

        return CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language=preferred_language,
        )

    def test_oauth_landing_contains_language_prefixed_redirect(self):
        """
        CRITICAL: Test OAuth landing page contains language-prefixed redirect URL.

        Current BUG: views_oauth_popup.py returns '/dashboard/' without prefix.
        After fix: Should contain '/en/dashboard/' (or user's preferred language).
        """
        self._create_profile(self.user)
        self.client.force_login(self.user)

        response = self.client.get("/en/oauth/landing/")
        content = response.content.decode()

        # The redirect URL in the page should have language prefix
        self.assertIn(
            "/en/dashboard/",
            content,
            "OAuth landing should contain language-prefixed redirect URL. "
            "Current implementation has hardcoded '/dashboard/' in views_oauth_popup.py",
        )

    def test_oauth_landing_new_user_has_language_prefix(self):
        """
        CRITICAL: Test new user OAuth redirect has language prefix.

        Current BUG: Returns '/create-profile/' without prefix.
        """
        # User without profile
        self.client.force_login(self.user)

        response = self.client.get("/en/oauth/landing/")
        content = response.content.decode()

        # Note: The template uses JSON encoding where hyphen is escaped as \u002D
        # Check for either the literal or escaped version
        has_prefix = (
            "/en/create-profile/" in content or "/en/create\\u002Dprofile/" in content
        )
        self.assertTrue(
            has_prefix,
            "OAuth landing for new user should have language-prefixed create-profile URL",
        )

    def test_check_auth_status_returns_language_prefixed_url(self):
        """
        CRITICAL: Test /api/auth/status/ returns language-prefixed redirect URL.

        Current BUG: Returns '/dashboard/' or '/create-profile/' without prefix.
        """
        self._create_profile(self.user, preferred_language="de")
        self.client.force_login(self.user)

        response = self.client.get("/api/auth/status/")
        data = response.json()

        self.assertTrue(data.get("authenticated"))
        redirect_url = data.get("redirect_url", "")

        # Should have language prefix based on user's preferred language
        self.assertTrue(
            redirect_url.startswith("/de/") or redirect_url.startswith("/en/"),
            f"API auth status redirect_url '{redirect_url}' should have language prefix",
        )


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class AllauthAdapterI18nTests(SiteTestMixin, TestCase):
    """Test Allauth adapters return language-prefixed URLs."""

    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(
            username="adapter@test.com",
            email="adapter@test.com",
            password="testpass123",
        )

    def _create_profile(self, user, preferred_language="en"):
        from crush_lu.models import CrushProfile

        return CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language=preferred_language,
        )

    def test_account_adapter_login_redirect_has_prefix(self):
        """
        CRITICAL: Test CrushAccountAdapter.get_login_redirect_url returns language-prefixed URL.

        Current BUG: adapter.py:70,73 return hardcoded '/dashboard/', '/create-profile/'.
        """
        from crush_lu.adapter import CrushAccountAdapter

        self._create_profile(self.user, preferred_language="de")

        request = self.factory.get("/")
        request.user = self.user
        request.META["HTTP_HOST"] = "crush.lu"
        request.LANGUAGE_CODE = "de"

        adapter = CrushAccountAdapter()
        redirect_url = adapter.get_login_redirect_url(request)

        self.assertTrue(
            redirect_url.startswith("/de/") or redirect_url.startswith("/en/"),
            f"Adapter redirect URL '{redirect_url}' should have language prefix. "
            "Fix adapter.py to use reverse() with language detection.",
        )

    def test_social_account_adapter_signup_redirect_has_prefix(self):
        """
        CRITICAL: Test CrushSocialAccountAdapter returns language-prefixed URL.

        Current BUG: adapter.py:25 returns hardcoded '/create-profile/'.
        """
        from crush_lu.adapter import CrushSocialAccountAdapter

        request = self.factory.get("/")
        request.META["HTTP_HOST"] = "crush.lu"
        request.LANGUAGE_CODE = "fr"

        adapter = CrushSocialAccountAdapter()
        redirect_url = adapter.get_signup_redirect_url(request)

        self.assertTrue(
            redirect_url.startswith("/fr/") or redirect_url.startswith("/en/"),
            f"Social adapter redirect URL '{redirect_url}' should have language prefix",
        )


# =============================================================================
# PART 3: PUSH NOTIFICATION URL TESTS (HIGH)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class PushNotificationI18nTests(SiteTestMixin, TestCase):
    """Test push notification URLs include language prefix."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="push@test.com", email="push@test.com", password="testpass123"
        )
        from crush_lu.models import CrushProfile

        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language="de",  # User prefers German
        )

    def _create_event(self):
        from crush_lu.models import MeetupEvent

        return MeetupEvent.objects.create(
            title="Test Event",
            description="Test",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=1),
            location="Luxembourg",
            address="123 Test St",
            max_participants=20,
            registration_deadline=timezone.now(),
            is_published=True,
        )

    def test_event_reminder_url_uses_reverse(self):
        """
        Verify push_notifications.py uses reverse() for event URLs.

        FIXED: push_notifications.py now uses get_user_language_url()
        which calls reverse() with user's preferred_language.
        """
        import inspect
        from crush_lu import push_notifications

        source = inspect.getsource(push_notifications.send_event_reminder)

        # Verify the fix is in place - should use get_user_language_url
        self.assertIn(
            "get_user_language_url",
            source,
            "send_event_reminder should use get_user_language_url for i18n URLs",
        )

        # Verify hardcoded URL pattern is NOT present
        self.assertNotIn(
            'f"/events/{event.id}/"',
            source,
            "Hardcoded URL pattern should NOT be present after fix",
        )

    @patch("crush_lu.push_notifications.send_push_notification")
    def test_profile_approved_url_has_language_prefix(self, mock_send):
        """
        CRITICAL: Test profile approved notification URL has language prefix.

        Current BUG: push_notifications.py:213 uses hardcoded '/dashboard/'
        """
        from crush_lu.push_notifications import send_profile_approved_notification
        from crush_lu.models import PushSubscription

        mock_send.return_value = {"success": 1, "failed": 0, "total": 1}

        PushSubscription.objects.create(
            user=self.user,
            endpoint="https://test.com",
            p256dh_key="key",
            auth_key="auth",
            enabled=True,
            notify_profile_updates=True,
        )

        send_profile_approved_notification(self.user)

        if mock_send.called:
            call_kwargs = mock_send.call_args[1]
            url = call_kwargs.get("url", "")

            self.assertTrue(
                url.startswith("/de/"),
                f"Push URL '{url}' should use user's preferred language 'de'",
            )

    def test_connection_notification_url_uses_reverse(self):
        """
        Verify push_notifications.py uses reverse() for connection URLs.

        FIXED: push_notifications.py now uses get_user_language_url()
        which calls reverse() with user's preferred_language.
        """
        import inspect
        from crush_lu import push_notifications

        source = inspect.getsource(push_notifications.send_new_connection_notification)

        # Verify the fix is in place - should use get_user_language_url
        self.assertIn(
            "get_user_language_url",
            source,
            "send_new_connection_notification should use get_user_language_url for i18n URLs",
        )

        # Verify hardcoded URL pattern is NOT present
        self.assertNotIn(
            '"/connections/"',
            source,
            "Hardcoded '/connections/' URL should NOT be present after fix",
        )


# =============================================================================
# PART 4: SEO TEMPLATE TAGS TESTS (HIGH)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class SEOTagsTests(TestCase):
    """Test SEO template tags for i18n."""

    def setUp(self):
        self.factory = RequestFactory()

    def test_hreflang_tags_generated_for_all_languages(self):
        """Test hreflang tags are generated for all supported languages."""
        request = self.factory.get("/en/about/")

        template = Template("""
            {% load seo_tags %}
            {% hreflang_tags %}
        """)

        context = Context({"request": request})
        rendered = template.render(context)

        # Should have hreflang for all languages
        self.assertIn('hreflang="en"', rendered)
        self.assertIn('hreflang="de"', rendered)
        self.assertIn('hreflang="fr"', rendered)
        self.assertIn('hreflang="x-default"', rendered)

    def test_hreflang_urls_correct(self):
        """Test hreflang URLs are correctly formatted."""
        request = self.factory.get("/en/about/")

        template = Template("""
            {% load seo_tags %}
            {% hreflang_tags %}
        """)

        context = Context({"request": request})
        rendered = template.render(context)

        # URLs should be correct
        self.assertIn("https://crush.lu/en/about/", rendered)
        self.assertIn("https://crush.lu/de/about/", rendered)
        self.assertIn("https://crush.lu/fr/about/", rendered)

    def test_canonical_url_self_referencing(self):
        """Test canonical URL points to current page (self-referencing)."""
        request = self.factory.get("/de/events/")

        template = Template("""
            {% load seo_tags %}
            {% canonical_url %}
        """)

        context = Context({"request": request})
        rendered = template.render(context).strip()

        self.assertEqual(rendered, "https://crush.lu/de/events/")

    def test_localized_url_generates_correct_url(self):
        """Test localized_url generates URL for specific language."""
        request = self.factory.get("/en/about/")

        template = Template("""
            {% load seo_tags %}
            {% localized_url 'fr' %}
        """)

        context = Context({"request": request})
        rendered = template.render(context).strip()

        self.assertEqual(rendered, "/fr/about/")

    def test_localized_url_with_complex_path(self):
        """Test localized_url works with complex paths."""
        request = self.factory.get("/en/events/123/")

        template = Template("""
            {% load seo_tags %}
            {% localized_url 'de' %}
        """)

        context = Context({"request": request})
        rendered = template.render(context).strip()

        self.assertEqual(rendered, "/de/events/123/")


# =============================================================================
# PART 5: LANGUAGE SWITCHER TESTS (MEDIUM)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class LanguageSwitcherTests(SiteTestMixin, TestCase):
    """Test language switcher functionality."""

    def setUp(self):
        self.client = Client()

    def test_set_language_view_changes_language(self):
        """Test Django set_language view changes language."""
        # Start on English page
        response = self.client.get("/en/")
        self.assertEqual(response.status_code, 200)

        # Switch to German
        response = self.client.post(
            "/i18n/setlang/", {"language": "de", "next": "/de/"}, follow=True
        )

        # Should redirect to German URL
        self.assertEqual(response.status_code, 200)

    def test_language_cookie_set(self):
        """Test language preference is saved in cookie."""
        # Set language to French
        self.client.post("/i18n/setlang/", {"language": "fr", "next": "/fr/"})

        # Cookie should be set
        self.assertEqual(self.client.cookies.get("django_language").value, "fr")

    def test_language_switcher_preserves_path(self):
        """Test language switcher keeps user on same page path."""
        from crush_lu.models import MeetupEvent

        event = MeetupEvent.objects.create(
            title="Test Event",
            description="Test",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test St",
            max_participants=20,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

        # Switch from English event detail to French
        response = self.client.post(
            "/i18n/setlang/",
            {"language": "fr", "next": f"/fr/events/{event.id}/"},
            follow=True,
        )

        # Should be on French version of same page
        self.assertIn(f"/fr/events/{event.id}/", response.request["PATH_INFO"])


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class ExplicitLanguageChoiceTests(SiteTestMixin, TestCase):
    """``language_explicitly_set``: telling a chosen "en" from the default one.

    ``preferred_language`` is ``default="en"`` and non-blank, so its value
    alone cannot answer "did the member choose this?" — which is the only
    question that matters on routes outside ``i18n_patterns``, where there is
    no /fr/ prefix and LocaleMiddleware falls back to Accept-Language.
    """

    def setUp(self):
        from crush_lu.models import CrushProfile

        self.user = User.objects.create_user(
            username="lang-choice@crush.lu",
            email="lang-choice@crush.lu",
            password="password123",
        )
        self.profile = CrushProfile.objects.create(
            user=self.user, gender="F", location="Luxembourg"
        )
        # Without consent the middleware 302s every POST to /i18n/setlang/ and
        # the switcher never runs — which these tests cannot see directly,
        # because "the flag was not set" is also what a redirect looks like.
        UserDataConsent.objects.update_or_create(
            user=self.user,
            defaults={
                "powerup_consent_given": True,
                "crushlu_consent_given": True,
            },
        )
        self.client = Client(HTTP_HOST="crush.lu")
        self.client.force_login(self.user)

    def _switch_to(self, language):
        response = self.client.post(
            "/i18n/setlang/", {"language": language, "next": f"/{language}/"}
        )
        # Pin that the switcher itself answered. A consent or login redirect
        # also leaves the flag unset, so without this the negative assertions
        # below would pass on a request that never reached the view at all.
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            f"/{language}/",
            "expected the switcher redirect, not a middleware bounce",
        )
        return response

    def test_a_fresh_profile_has_not_answered(self):
        self.assertEqual(self.profile.preferred_language, "en")
        self.assertFalse(self.profile.language_explicitly_set)

    def test_choosing_english_on_an_english_profile_is_still_an_answer(self):
        """The case the old change-only early-out dropped on the floor.

        ``set_language_with_profile`` wrote only ``if old != new``. For a
        default-"en" member choosing English there is no change, so nothing was
        written and the one member whose intent we most needed on record left
        no trace at all. The write is now keyed on either half being stale.
        """
        self._switch_to("en")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.preferred_language, "en")
        self.assertTrue(
            self.profile.language_explicitly_set,
            "a no-op pick still has to record that the member picked",
        )

    def test_choosing_a_different_language_records_both_halves(self):
        self._switch_to("fr")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.preferred_language, "fr")
        self.assertTrue(self.profile.language_explicitly_set)

    def test_switching_back_to_english_keeps_the_flag_set(self):
        """fr then en: the value returns to the default, the answer does not."""
        self._switch_to("fr")
        self._switch_to("en")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.preferred_language, "en")
        self.assertTrue(self.profile.language_explicitly_set)

    def test_an_unsupported_language_is_not_an_answer(self):
        self._switch_to("xx")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.preferred_language, "en")
        self.assertFalse(self.profile.language_explicitly_set)

    def test_a_switch_always_writes_both_columns(self):
        """Guards the interleaving described in review, without racing threads.

        ``update_fields`` writes ONLY the columns it names, so a save that
        omits the half it thinks is unchanged lets two overlapping switches
        blend: both read en/False, one picks fr and saves, then the one picking
        en saves without ``preferred_language`` because its own stale copy
        already said "en" — and the row lands on fr/True. Naming both columns
        every time is what makes the later save overwrite cleanly, so that is
        the invariant pinned here.
        """
        from crush_lu.models import CrushProfile

        seen = []
        original_save = CrushProfile.save

        def spy(instance, *args, **kwargs):
            seen.append(kwargs.get("update_fields"))
            return original_save(instance, *args, **kwargs)

        # 'en' is the no-op pick — the one whose update_fields used to be
        # short, and so exactly the one that corrupted the row.
        with patch.object(CrushProfile, "save", spy):
            self._switch_to("en")

        writes = [set(f) for f in seen if f]
        self.assertIn(
            {"preferred_language", "language_explicitly_set"},
            writes,
            f"both columns must be written together; saw {writes}",
        )

    def test_first_submission_does_not_overwrite_an_answered_language(self):
        """``create_profile`` infers the language from the URL prefix.

        That is an inference on an EXISTING profile, so it has to yield to an
        explicit pick exactly as the LuxID path does — otherwise opening a
        /fr/create-profile/ link on another device erases a deliberate English.
        This one is the more damaging of the two: it saves the whole row, so
        the flag would survive as True while the answer it vouches for had been
        swapped underneath it, and get_onscreen_language reads the resulting
        stored "fr" as self-evidently chosen without consulting the flag again.
        """
        self.profile.language_explicitly_set = True
        self.profile.save(update_fields=["language_explicitly_set"])

        self._submit_profile_from_french()

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.preferred_language, "en")
        self.assertTrue(self.profile.language_explicitly_set)

    def test_first_submission_still_infers_when_nobody_has_answered(self):
        """The other side: unchanged behaviour for the majority case."""
        self.assertFalse(self.profile.language_explicitly_set)

        self._submit_profile_from_french()

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.preferred_language, "fr")
        self.assertFalse(
            self.profile.language_explicitly_set,
            "inferring a language is not the member answering",
        )

    def _run_login_language_sync(self, session_lang):
        """Drive sync_language_preference_on_login with a session language.

        Production cannot reach this handler: it reads
        ``request.session["django_language"]``, and nothing writes a language
        key into the session — LocaleMiddleware does not, Django 6's
        set_language sets only the cookie, and LANGUAGE_SESSION_KEY was removed
        in 4.0. The test populates the key by hand so the guard is exercised
        rather than trusted to stay unreachable.
        """
        from crush_lu import signals as crush_signals

        request = RequestFactory().get("/", HTTP_HOST="crush.lu")
        request.session = {"django_language": session_lang}
        crush_signals.sync_language_preference_on_login(
            sender=None, request=request, user=self.user
        )
        self.profile.refresh_from_db()

    def test_login_sync_does_not_replace_an_explicit_english(self):
        self.profile.language_explicitly_set = True
        self.profile.save(update_fields=["language_explicitly_set"])

        self._run_login_language_sync("fr")

        self.assertEqual(self.profile.preferred_language, "en")
        self.assertTrue(self.profile.language_explicitly_set)

    def test_login_sync_still_fills_in_an_unanswered_language(self):
        """Unchanged behaviour where nobody has answered."""
        self.assertFalse(self.profile.language_explicitly_set)

        self._run_login_language_sync("fr")

        self.assertEqual(self.profile.preferred_language, "fr")
        self.assertFalse(self.profile.language_explicitly_set)

    def test_a_stale_full_row_save_cannot_revert_a_language_choice(self):
        """Model-level protection, because there are ~33 of these call sites.

        Any full-row save writes every column from an instance loaded when the
        request began, so a switch landing mid-request gets pushed back to its
        old value — reverting language_explicitly_set to False turns an answered
        English into "never asked" and off-prefix pages resume following
        Accept-Language. Chasing each caller was losing to the third one found
        (the settings autosave), so CrushProfile.save() now restores language
        columns this save did not itself set, off the same row read it already
        does for the verified phone.
        """
        from crush_lu.models import CrushProfile

        stale = CrushProfile.objects.get(pk=self.profile.pk)
        self.assertEqual(stale.preferred_language, "en")
        self.assertFalse(stale.language_explicitly_set)

        # The member picks English in another tab; it commits.
        CrushProfile.objects.filter(pk=self.profile.pk).update(
            preferred_language="en", language_explicitly_set=True
        )

        # The long-running request finishes and saves its whole row.
        stale.bio = "edited in the other tab"
        stale.save()

        self.profile.refresh_from_db()
        self.assertTrue(
            self.profile.language_explicitly_set,
            "a save that never touched the language must not revert it",
        )
        self.assertEqual(self.profile.bio, "edited in the other tab")

    def test_a_deliberate_language_change_still_saves(self):
        """The protection must not swallow real edits — only untouched ones."""
        from crush_lu.models import CrushProfile

        profile = CrushProfile.objects.get(pk=self.profile.pk)
        profile.preferred_language = "de"
        profile.save()

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.preferred_language, "de")

    def test_the_settings_autosave_cannot_revert_a_language_choice(self):
        """The specific caller review flagged: form.save() is a full-row save."""

        from crush_lu.models import CrushProfile

        import crush_lu.views as crush_views

        self.profile.is_approved = True
        self.profile.verification_status = "verified"
        self.profile.save()

        # The switch has to land AFTER the view loads the profile and before
        # form.save(). Committing it before the POST proves nothing — the view
        # would just read the fresh row and there would be no staleness to
        # clobber. _get_profile_form_initial_data runs in exactly that window.
        original = crush_views._get_profile_form_initial_data

        def switch_lands_now(profile_arg):
            CrushProfile.objects.filter(pk=self.profile.pk).update(
                preferred_language="en", language_explicitly_set=True
            )
            return original(profile_arg)

        with patch.object(
            crush_views, "_get_profile_form_initial_data", switch_lands_now
        ):
            self._autosave_event_languages()

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.event_languages, ["en", "fr"])
        self.assertTrue(
            self.profile.language_explicitly_set,
            "the autosave must not revert the flag it never touched",
        )

    def _autosave_event_languages(self):
        import json

        response = self.client.post(
            "/api/profile/settings/",
            data=json.dumps(
                {"section": "event_identity", "event_languages": ["en", "fr"]}
            ),
            content_type="application/json",
            HTTP_HOST="crush.lu",
        )
        # Assert the save actually happened. "about" was folded into
        # "event_identity" by the 2026 redesign and now falls through to
        # "Invalid section", writing nothing — which would satisfy the caller's
        # assertions for entirely the wrong reason.
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json().get("success"), response.content)
        return response

    def test_a_switch_landing_mid_submission_is_not_clobbered(self):
        """The interleaving raised in review, made deterministic.

        The submission holds an instance loaded when the form was built and
        then saves the WHOLE row, so a switch committing in between used to be
        overwritten twice over: the inference wrote its French, and the stale
        ``language_explicitly_set=False`` went back over the True the switch had
        just set. Re-reading both columns inside the transaction is what fixes
        it; in production the FOR UPDATE also stops the switch landing between
        that read and the save, which SQLite cannot express here
        (``has_select_for_update`` is False) — so this pins the re-read half.

        The switch is injected through ``is_valid_language`` because the view
        calls it after loading the profile and before opening the transaction,
        which is exactly the window being tested.
        """
        import crush_lu.views as crush_views
        from crush_lu.models import CrushProfile

        original = crush_views.is_valid_language

        def switch_lands_now(lang_code):
            # The member picks English in another tab, and it commits.
            CrushProfile.objects.filter(pk=self.profile.pk).update(
                preferred_language="en", language_explicitly_set=True
            )
            return original(lang_code)

        with patch.object(crush_views, "is_valid_language", switch_lands_now):
            self._submit_profile_from_french()

        self.profile.refresh_from_db()
        self.assertEqual(
            self.profile.preferred_language,
            "en",
            "the inference must not overwrite a switch that already committed",
        )
        self.assertTrue(
            self.profile.language_explicitly_set,
            "the full-row save must not revert the flag to its stale False",
        )

    def _submit_profile_from_french(self):
        """POST a first profile submission through the /fr/ prefix."""
        from allauth.account.models import EmailAddress
        from django.urls import reverse
        from django.utils.translation import override as translation_override

        EmailAddress.objects.update_or_create(
            user=self.user,
            email=self.user.email,
            defaults={"verified": True, "primary": True},
        )
        # The submission gate needs a verified phone and a seen coach intro.
        self.profile.phone_number = "+35212345678"
        self.profile.phone_verified = True
        self.profile.phone_verified_at = timezone.now()
        self.profile.coach_intro_seen_at = timezone.now()
        self.profile.save()
        self.assertNotIn(
            self.profile.verification_status,
            ("pending", "verified"),
            "precondition: this must count as a FIRST submission",
        )

        with translation_override("fr"):
            url = reverse("crush_lu:create_profile")
        self.assertTrue(url.startswith("/fr/"), url)

        response = self.client.post(
            url,
            {
                "phone_number": "+35212345678",
                "date_of_birth": (
                    timezone.now().date() - timedelta(days=30 * 365)
                ).isoformat(),
                "gender": "F",
                "location": "canton-luxembourg",
                "bio": "Testing bio",
                "interests": "Reading, Hiking",
                "event_languages": ["en", "fr"],
            },
            follow=True,
            HTTP_HOST="crush.lu",
        )
        self.profile.refresh_from_db()
        self.assertEqual(
            self.profile.verification_status,
            "pending",
            "the submission must actually have gone through",
        )
        return response

    def test_get_onscreen_language_prefers_an_answered_english(self):
        from crush_lu.utils.i18n import get_onscreen_language

        self.profile.language_explicitly_set = True
        self.profile.save(update_fields=["language_explicitly_set"])

        request = RequestFactory().get("/")
        request.LANGUAGE_CODE = "fr"

        self.assertEqual(get_onscreen_language(user=self.user, request=request), "en")

    def test_get_onscreen_language_still_defers_for_an_unanswered_english(self):
        """The majority case must not regress: no answer, follow the browser."""
        from crush_lu.utils.i18n import get_onscreen_language

        request = RequestFactory().get("/")
        request.LANGUAGE_CODE = "fr"

        self.assertEqual(get_onscreen_language(user=self.user, request=request), "fr")

    def test_signup_inferring_a_language_is_not_an_answer(self):
        """Profile creation seeds preferred_language from request.LANGUAGE_CODE.

        That is a guess made on the member's behalf, so it must leave the flag
        alone — otherwise every profile is born "explicit" and the flag says
        nothing. A stored fr still wins on screen, but on its own evidence.
        """
        from crush_lu.models import CrushProfile

        inferred = CrushProfile.objects.create(
            user=User.objects.create_user(
                username="inferred@crush.lu",
                email="inferred@crush.lu",
                password="password123",
            ),
            gender="M",
            location="Luxembourg",
            preferred_language="fr",
        )
        self.assertFalse(inferred.language_explicitly_set)


# =============================================================================
# PART 6: USER LANGUAGE PREFERENCE TESTS (LOW)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class UserLanguagePreferenceTests(SiteTestMixin, TestCase):
    """Test user language preference storage and usage."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="langpref@test.com",
            email="langpref@test.com",
            password="testpass123",
        )

    def test_preferred_language_field_exists(self):
        """Test CrushProfile has preferred_language field."""
        from crush_lu.models import CrushProfile

        profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language="en",
        )

        self.assertEqual(profile.preferred_language, "en")

    def test_preferred_language_accepts_all_languages(self):
        """Test preferred_language accepts all valid language codes."""
        from crush_lu.models import CrushProfile

        profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
        )

        for lang in ["en", "de", "fr"]:
            profile.preferred_language = lang
            profile.save()
            profile.refresh_from_db()
            self.assertEqual(profile.preferred_language, lang)

    def test_preferred_language_defaults_to_english(self):
        """Test preferred_language defaults to 'en'."""
        from crush_lu.models import CrushProfile

        profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
        )

        self.assertEqual(profile.preferred_language, "en")


# =============================================================================
# PART 7: JAVASCRIPT REDIRECT URL TESTS (MEDIUM)
# =============================================================================


class JavaScriptI18nTests(TestCase):
    """Test JavaScript files for hardcoded URLs that need fixing."""

    def test_event_voting_js_uses_template_url(self):
        """
        Verify event-voting.js accepts redirect URL from template.

        FIXED: JavaScript now reads resultsUrl from data-results-url attribute
        set by the template using {% url %} tag with language prefix.
        """
        import os

        # Navigate from crush_lu/tests/ up to crush_lu/static/crush_lu/js/
        crush_lu_dir = os.path.dirname(os.path.dirname(__file__))
        js_path = os.path.join(
            crush_lu_dir, "static", "crush_lu", "js", "event-voting.js"
        )

        with open(js_path, "r") as f:
            content = f.read()

        # Verify the fix is in place - should use this.resultsUrl
        self.assertIn(
            "this.resultsUrl",
            content,
            "event-voting.js should use this.resultsUrl for i18n-compatible redirects",
        )

        # Verify it reads from data attribute
        self.assertIn(
            "dataset.resultsUrl",
            content,
            "event-voting.js should read results URL from data attribute",
        )

        # Verify hardcoded URL is NOT used for redirects
        self.assertNotIn(
            "window.location.href = `/events/${this.eventId}/voting/results/`",
            content,
            "Hardcoded redirect URL should NOT be present after fix",
        )


class CompiledCatalogTests(TestCase):
    """Guard the compiled .mo binaries against bad recompiles.

    A hand-rolled compile once shipped .mo files with no metadata entry and
    with fuzzy entries included. The first makes gettext fall back to ASCII,
    so the first non-ASCII string raises UnicodeDecodeError and every DE/FR
    request 500s; the second silently publishes translations that were
    flagged as unreliable ("Stations" -> "Statut").
    """

    CATALOGS = [
        (lang, domain) for lang in ("de", "fr") for domain in ("django", "djangojs")
    ]

    def _catalog_path(self, lang, domain, ext):
        import os

        crush_lu_dir = os.path.dirname(os.path.dirname(__file__))
        return os.path.join(
            crush_lu_dir, "locale", lang, "LC_MESSAGES", f"{domain}.{ext}"
        )

    def test_compiled_catalogs_declare_utf8(self):
        """Every .mo must carry the metadata entry declaring charset=UTF-8."""
        import gettext

        for lang, domain in self.CATALOGS:
            with self.subTest(lang=lang, domain=domain):
                path = self._catalog_path(lang, domain, "mo")
                # This is the exact loader Django uses; without the metadata
                # entry it raises UnicodeDecodeError on the first non-ASCII
                # translation.
                with open(path, "rb") as fh:
                    translation = gettext.GNUTranslations(fh)

                charset = translation.info().get("content-type", "")
                self.assertIn(
                    "charset=UTF-8",
                    charset,
                    f"{lang}/{domain}.mo must declare charset=UTF-8; "
                    f"recompile it from the .po with msgfmt or "
                    f"polib.pofile(...).save_as_mofile(...)",
                )

    def test_compiled_catalogs_exclude_fuzzy_entries(self):
        """Fuzzy entries are unreviewed guesses and must not be compiled in."""
        import polib

        for lang, domain in self.CATALOGS:
            with self.subTest(lang=lang, domain=domain):
                po = polib.pofile(self._catalog_path(lang, domain, "po"))
                mo = polib.mofile(self._catalog_path(lang, domain, "mo"))

                compiled = {entry.msgid_with_context for entry in mo}
                leaked = sorted(
                    entry.msgid
                    for entry in po.fuzzy_entries()
                    if entry.msgid_with_context in compiled
                )

                self.assertEqual(
                    leaked,
                    [],
                    f"{lang}/{domain}.mo contains {len(leaked)} fuzzy "
                    f"entries, e.g. {leaked[:3]}",
                )


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class JavaScriptCatalogLanguageTests(SiteTestMixin, TestCase):
    """The JS catalog must match the page that asked for it.

    The catalog is mounted outside i18n_patterns, so LocaleMiddleware has no
    prefix to read and negotiates from the cookie / Accept-Language instead.
    Landing on /fr/ with an English Accept-Language and no cookie would
    otherwise render every gettext() string in English on a French page.
    """

    # 'Update Now' as translated in each compiled djangojs catalog.
    EXPECTED = {
        "fr": "Mettre à jour",
        "de": "Jetzt aktualisieren",
    }
    PROBE_MSGID = "Update Now"

    def _lookup(self, body, msgid):
        """Read one msgid out of the served catalog.

        Django emits the catalog as JSON with ensure_ascii=True, so accented
        translations appear escaped ("Mettre \\u00e0 jour") and cannot be
        substring-matched against the literal.
        """
        import json
        import re

        match = re.search(r'"%s":\s*("(?:[^"\\]|\\.)*")' % re.escape(msgid), body)
        self.assertIsNotNone(match, f"{msgid!r} missing from the served catalog")
        return json.loads(match.group(1))

    def test_language_comes_from_url_not_accept_language(self):
        for lang, expected in self.EXPECTED.items():
            with self.subTest(lang=lang):
                # Accept-Language deliberately disagrees with the URL.
                response = self.client.get(
                    f"/jsi18n/{lang}/", headers={"accept-language": "en"}
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    self._lookup(response.content.decode("utf-8"), self.PROBE_MSGID),
                    expected,
                    f"/jsi18n/{lang}/ must serve the {lang} catalog "
                    f"regardless of Accept-Language",
                )

    def test_unprefixed_route_still_follows_accept_language(self):
        """The legacy route is unchanged — it is why the <lang> route exists."""
        response = self.client.get("/jsi18n/", headers={"accept-language": "fr"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._lookup(response.content.decode("utf-8"), self.PROBE_MSGID),
            self.EXPECTED["fr"],
        )

    def test_unsupported_language_is_404(self):
        """An unknown code must 404 rather than quietly serve a default."""
        for bad in ("xx", "zz-ZZ", "en-US-posix"):
            with self.subTest(lang=bad):
                response = self.client.get(f"/jsi18n/{bad}/")
                self.assertEqual(response.status_code, 404)

    def _signed_in(self):
        from django.contrib.auth.models import User

        self.client.force_login(
            User.objects.create_user("catalog@example.com"),
            backend="django.contrib.auth.backends.ModelBackend",
        )

    def test_the_current_version_is_kept_by_the_browser(self):
        """100 KB in German and French, asked for by every page."""
        from crush_lu.views_language import LanguageScopedJavaScriptCatalog

        self._signed_in()
        for lang in ("en", "de", "fr"):
            with self.subTest(lang=lang):
                version = LanguageScopedJavaScriptCatalog.version(lang)
                # No session, no member: nothing to look up, and no
                # "Vary: Cookie", which would make browsers ask again.
                with self.assertNumQueries(0):
                    response = self.client.get(
                        f"/jsi18n/{lang}/?v={version}", HTTP_HOST="crush.lu"
                    )
                self.assertEqual(response.status_code, 200)
                self.assertIn("max-age=31536000", response["Cache-Control"])
                self.assertIn("immutable", response["Cache-Control"])
                self.assertNotIn("cookie", response["Vary"].lower())

    def test_another_version_is_served_but_not_kept(self):
        """During a release an old page can reach the new code."""
        for query in ("", "?v=", "?v=000000000000"):
            with self.subTest(query=query):
                response = self.client.get(f"/jsi18n/fr/{query}")
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("Cache-Control", response)

    def test_the_version_follows_the_content(self):
        from crush_lu.views_language import LanguageScopedJavaScriptCatalog

        versions = {
            lang: LanguageScopedJavaScriptCatalog.version(lang)
            for lang in ("en", "de", "fr")
        }
        self.assertEqual(len(set(versions.values())), 3)
        self.assertEqual(LanguageScopedJavaScriptCatalog.version("xx"), "")
        page = self.client.get("/fr/", HTTP_HOST="crush.lu").content.decode()
        self.assertIn(f'/jsi18n/fr/?v={versions["fr"]}"', page)

    def test_base_template_requests_the_page_language(self):
        """base.html must pass LANGUAGE_CODE, not use the unprefixed route."""
        import os

        crush_lu_dir = os.path.dirname(os.path.dirname(__file__))
        base_path = os.path.join(crush_lu_dir, "templates", "crush_lu", "base.html")
        with open(base_path, encoding="utf-8") as fh:
            content = fh.read()

        self.assertIn(
            "{% url 'javascript-catalog-lang' LANGUAGE_CODE %}",
            content,
            "base.html must request the catalog for the page's language",
        )


# =============================================================================
# PART 8: EMAIL URL TESTS (HIGH)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class EmailI18nURLTests(TestCase):
    """Test that email helper functions generate correct language-prefixed URLs."""

    def setUp(self):
        from crush_lu.models import CrushProfile, MeetupEvent, EventRegistration
        from django.utils import timezone
        from datetime import timedelta

        self.user = User.objects.create_user(
            username="emailtest@test.com",
            email="emailtest@test.com",
            password="testpass123",
            first_name="Email",
            last_name="Test",
        )

        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language="de",  # German preference
        )

        self.event = MeetupEvent.objects.create(
            title="Test Event",
            description="Test Description",
            location="Luxembourg City",
            date_time=timezone.now() + timedelta(days=7),
            registration_deadline=timezone.now() + timedelta(days=5),
            max_participants=20,
            event_type="mixer",
            is_published=True,
        )

        self.registration = EventRegistration.objects.create(
            event=self.event, user=self.user, status="confirmed"
        )

    def test_get_user_language_url_uses_preferred_language(self):
        """Test get_user_language_url uses user's preferred_language."""
        from crush_lu.email_helpers import get_user_language_url
        from django.test import RequestFactory

        factory = RequestFactory()
        request = factory.get("/en/dashboard/")

        # User prefers German
        self.profile.preferred_language = "de"
        self.profile.save()

        url = get_user_language_url(self.user, "crush_lu:event_list", request)

        # Should use user's preferred language (de)
        self.assertIn(
            "/de/events/",
            url,
            f"URL should use user's preferred_language (de), got: {url}",
        )

    def test_get_user_language_url_falls_back_to_english(self):
        """Test get_user_language_url falls back to English when no preference."""
        from crush_lu.email_helpers import get_user_language_url
        from django.test import RequestFactory
        from django.utils.translation import deactivate

        factory = RequestFactory()
        request = factory.get("/fr/dashboard/")

        # Remove language preference
        self.profile.preferred_language = ""
        self.profile.save()

        # Deactivate any thread-local language to ensure clean fallback test
        # This prevents interference from other tests running in parallel
        deactivate()

        url = get_user_language_url(self.user, "crush_lu:event_list", request)

        # Should fall back to English
        self.assertIn(
            "/en/events/",
            url,
            f"URL should fall back to /en/ when no preference, got: {url}",
        )

    def test_get_user_language_url_french_user(self):
        """Test get_user_language_url works for French users."""
        from crush_lu.email_helpers import get_user_language_url
        from django.test import RequestFactory

        factory = RequestFactory()
        request = factory.get("/en/dashboard/")

        # User prefers French
        self.profile.preferred_language = "fr"
        self.profile.save()

        url = get_user_language_url(self.user, "crush_lu:event_list", request)

        # Should use French
        self.assertIn(
            "/fr/events/", url, f"URL should use French for FR user, got: {url}"
        )

    def test_get_user_language_url_with_kwargs(self):
        """Test get_user_language_url works with URL kwargs."""
        from crush_lu.email_helpers import get_user_language_url
        from django.test import RequestFactory

        factory = RequestFactory()
        request = factory.get("/en/dashboard/")

        # User prefers German
        self.profile.preferred_language = "de"
        self.profile.save()

        url = get_user_language_url(
            self.user,
            "crush_lu:event_detail",
            request,
            kwargs={"event_id": self.event.id},
        )

        # Should use German with event ID
        self.assertIn(
            f"/de/events/{self.event.id}/",
            url,
            f"URL should have /de/events/{self.event.id}/, got: {url}",
        )

    def test_email_context_has_language_prefixed_urls(self):
        """Test that email context variables have language-prefixed URLs."""
        from crush_lu.email_helpers import get_user_language_url
        from django.test import RequestFactory

        factory = RequestFactory()
        request = factory.get("/en/dashboard/")

        # User prefers German
        self.profile.preferred_language = "de"
        self.profile.save()

        # Build URLs like the email helper functions do
        events_url = get_user_language_url(self.user, "crush_lu:event_list", request)
        event_url = get_user_language_url(
            self.user,
            "crush_lu:event_detail",
            request,
            kwargs={"event_id": self.event.id},
        )
        cancel_url = get_user_language_url(
            self.user,
            "crush_lu:event_cancel",
            request,
            kwargs={"event_id": self.event.id},
        )

        # All should have German prefix
        self.assertIn("/de/events/", events_url)
        self.assertIn(f"/de/events/{self.event.id}/", event_url)
        self.assertIn(f"/de/events/{self.event.id}/cancel/", cancel_url)

    def test_user_without_profile_defaults_to_english(self):
        """Test that users without CrushProfile get English URLs."""
        from crush_lu.email_helpers import get_user_language_url
        from django.test import RequestFactory

        factory = RequestFactory()
        request = factory.get("/de/dashboard/")

        # Create user without profile
        user_no_profile = User.objects.create_user(
            username="noprofile@test.com",
            email="noprofile@test.com",
            password="testpass123",
        )

        url = get_user_language_url(user_no_profile, "crush_lu:event_list", request)

        # Should fall back to English
        self.assertIn(
            "/en/events/",
            url,
            f"URL should fall back to /en/ for user without profile, got: {url}",
        )


# =============================================================================
# PART 9: EMAIL BASE URLS AND UNSUBSCRIBE TESTS (CRITICAL)
# =============================================================================


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class EmailBaseURLsTests(SiteTestMixin, TestCase):
    """Test email footer URLs are correctly generated with i18n prefixes."""

    def setUp(self):
        from crush_lu.models import CrushProfile
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.request = self.factory.get("/en/")
        self.request.META["HTTP_HOST"] = "crush.lu"
        self.request.META["wsgi.url_scheme"] = "https"

        self.user = User.objects.create_user(
            username="footer@test.com",
            email="footer@test.com",
            password="testpass123",
            first_name="Footer",
            last_name="Test",
        )

        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language="de",  # German preference
        )

    def test_get_email_base_urls_returns_all_footer_urls(self):
        """Test get_email_base_urls returns all required footer URLs."""
        from crush_lu.email_helpers import get_email_base_urls

        base_urls = get_email_base_urls(self.user, self.request)

        # Should have all required keys
        required_keys = ["home_url", "about_url", "events_url", "settings_url"]
        for key in required_keys:
            self.assertIn(key, base_urls, f"Missing key: {key}")
            self.assertIsNotNone(base_urls[key], f"Key {key} is None")

    def test_get_email_base_urls_uses_user_language(self):
        """Test get_email_base_urls uses user's preferred language."""
        from crush_lu.email_helpers import get_email_base_urls

        # German user
        self.profile.preferred_language = "de"
        self.profile.save()

        base_urls = get_email_base_urls(self.user, self.request)

        self.assertIn("/de/", base_urls["home_url"])
        self.assertIn("/de/about/", base_urls["about_url"])
        self.assertIn("/de/events/", base_urls["events_url"])
        self.assertIn(
            "/de/id/profile/?section=account&sub=notifications",
            base_urls["settings_url"],
        )

    def test_get_email_base_urls_french_user(self):
        """Test get_email_base_urls works for French users."""
        from crush_lu.email_helpers import get_email_base_urls

        self.profile.preferred_language = "fr"
        self.profile.save()

        base_urls = get_email_base_urls(self.user, self.request)

        self.assertIn("/fr/", base_urls["home_url"])
        self.assertIn("/fr/events/", base_urls["events_url"])

    def test_get_email_base_urls_english_user(self):
        """Test get_email_base_urls works for English users."""
        from crush_lu.email_helpers import get_email_base_urls

        self.profile.preferred_language = "en"
        self.profile.save()

        base_urls = get_email_base_urls(self.user, self.request)

        self.assertIn("/en/", base_urls["home_url"])
        self.assertIn("/en/events/", base_urls["events_url"])

    def test_get_email_base_urls_includes_domain(self):
        """Test get_email_base_urls includes full domain in URLs."""
        from crush_lu.email_helpers import get_email_base_urls

        base_urls = get_email_base_urls(self.user, self.request)

        # All URLs should include the domain
        # Use proper URL parsing instead of string operations
        from urllib.parse import urlparse

        for key, url in base_urls.items():
            parsed = urlparse(url)
            self.assertTrue(
                parsed.scheme in ("http", "https") and parsed.netloc,
                f"{key} should be an absolute URL with scheme and netloc, got: {url}",
            )


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class EmailUnsubscribeURLTests(SiteTestMixin, TestCase):
    """Test unsubscribe URL generation with i18n prefixes."""

    def setUp(self):
        from crush_lu.models import CrushProfile
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.request = self.factory.get("/en/")
        self.request.META["HTTP_HOST"] = "crush.lu"
        self.request.META["wsgi.url_scheme"] = "https"

        self.user = User.objects.create_user(
            username="unsub@test.com", email="unsub@test.com", password="testpass123"
        )

        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language="de",
        )

    def test_unsubscribe_url_has_language_prefix(self):
        """
        CRITICAL: Test unsubscribe URL includes language prefix.

        Before fix: /unsubscribe/{token}/ (causes 404)
        After fix: /de/unsubscribe/{token}/ (works correctly)
        """
        from crush_lu.email_helpers import get_unsubscribe_url

        url = get_unsubscribe_url(self.user, self.request)

        self.assertIsNotNone(url, "Unsubscribe URL should not be None")
        self.assertIn(
            "/de/unsubscribe/",
            url,
            f"Unsubscribe URL should have /de/ prefix for German user, got: {url}",
        )

    def test_unsubscribe_url_french_user(self):
        """Test unsubscribe URL for French user."""
        from crush_lu.email_helpers import get_unsubscribe_url

        self.profile.preferred_language = "fr"
        self.profile.save()

        url = get_unsubscribe_url(self.user, self.request)

        self.assertIn(
            "/fr/unsubscribe/",
            url,
            f"Unsubscribe URL should have /fr/ prefix, got: {url}",
        )

    def test_unsubscribe_url_contains_token(self):
        """Test unsubscribe URL contains user's token."""
        from crush_lu.email_helpers import get_unsubscribe_url
        from crush_lu.models import EmailPreference

        url = get_unsubscribe_url(self.user, self.request)

        # Get the token that was created
        email_prefs = EmailPreference.objects.get(user=self.user)
        token = str(email_prefs.unsubscribe_token)

        self.assertIn(
            token, url, f"Unsubscribe URL should contain token {token}, got: {url}"
        )


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class EmailContextWithUnsubscribeTests(SiteTestMixin, TestCase):
    """Test get_email_context_with_unsubscribe includes all required URLs."""

    def setUp(self):
        from crush_lu.models import CrushProfile
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.request = self.factory.get("/en/")
        self.request.META["HTTP_HOST"] = "crush.lu"
        self.request.META["wsgi.url_scheme"] = "https"

        self.user = User.objects.create_user(
            username="context@test.com",
            email="context@test.com",
            password="testpass123",
        )

        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language="de",
        )

    def test_context_includes_unsubscribe_url(self):
        """Test context includes unsubscribe_url."""
        from crush_lu.email_helpers import get_email_context_with_unsubscribe

        context = get_email_context_with_unsubscribe(self.user, self.request)

        self.assertIn("unsubscribe_url", context)
        self.assertIsNotNone(context["unsubscribe_url"])

    def test_context_includes_footer_urls(self):
        """Test context includes all footer URLs."""
        from crush_lu.email_helpers import get_email_context_with_unsubscribe

        context = get_email_context_with_unsubscribe(self.user, self.request)

        required_keys = ["home_url", "about_url", "events_url", "settings_url"]
        for key in required_keys:
            self.assertIn(key, context, f"Context missing {key}")

    def test_context_includes_extra_context(self):
        """Test extra context is merged correctly."""
        from crush_lu.email_helpers import get_email_context_with_unsubscribe

        context = get_email_context_with_unsubscribe(
            self.user, self.request, first_name="Test", custom_var="custom_value"
        )

        self.assertEqual(context["first_name"], "Test")
        self.assertEqual(context["custom_var"], "custom_value")

    def test_context_urls_use_user_language(self):
        """Test all URLs in context use user's preferred language."""
        from crush_lu.email_helpers import get_email_context_with_unsubscribe

        context = get_email_context_with_unsubscribe(self.user, self.request)

        # All URLs should have German prefix
        self.assertIn("/de/", context["home_url"])
        self.assertIn("/de/", context["about_url"])
        self.assertIn("/de/", context["events_url"])
        self.assertIn("/de/", context["settings_url"])
        self.assertIn("/de/", context["unsubscribe_url"])


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class EmailNotificationsI18nTests(SiteTestMixin, TestCase):
    """Test email_notifications.py functions use i18n-aware URLs."""

    def setUp(self):
        from crush_lu.models import CrushProfile, MeetupEvent
        from django.test import RequestFactory
        from django.utils import timezone
        from datetime import timedelta

        self.factory = RequestFactory()
        self.request = self.factory.get("/en/")
        self.request.META["HTTP_HOST"] = "crush.lu"
        self.request.META["wsgi.url_scheme"] = "https"

        self.user = User.objects.create_user(
            username="invite@test.com", email="invite@test.com", password="testpass123"
        )

        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            preferred_language="fr",  # French preference
        )

        self.event = MeetupEvent.objects.create(
            title="Private Event",
            description="Test",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test St",
            max_participants=20,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
            is_private_invitation=True,
        )

    def test_existing_user_invitation_urls_have_language_prefix(self):
        """Test send_existing_user_invitation_email uses i18n URLs."""
        from crush_lu.email_helpers import get_user_language_url

        # Simulate what the function does
        event_url = get_user_language_url(
            self.user,
            "crush_lu:event_detail",
            self.request,
            kwargs={"event_id": self.event.id},
        )
        dashboard_url = get_user_language_url(
            self.user, "crush_lu:dashboard", self.request
        )

        # French user should get French URLs
        self.assertIn("/fr/events/", event_url)
        self.assertIn("/fr/dashboard/", dashboard_url)

    def test_invitation_approval_urls_have_language_prefix(self):
        """Test invitation approval email uses i18n URLs."""
        from crush_lu.email_helpers import get_user_language_url, get_email_base_urls

        # Simulate what send_invitation_approval_email does
        event_url = get_user_language_url(
            self.user,
            "crush_lu:event_detail",
            self.request,
            kwargs={"event_id": self.event.id},
        )
        dashboard_url = get_user_language_url(
            self.user, "crush_lu:dashboard", self.request
        )
        base_urls = get_email_base_urls(self.user, self.request)

        # All should have French prefix
        self.assertIn("/fr/", event_url)
        self.assertIn("/fr/", dashboard_url)
        self.assertIn("/fr/", base_urls["events_url"])

    def test_invitation_rejection_includes_events_url(self):
        """Test invitation rejection email includes events_url in context."""
        from crush_lu.email_helpers import get_user_language_url

        # This was a bug - events_url was missing from context
        events_url = get_user_language_url(
            self.user, "crush_lu:event_list", self.request
        )

        self.assertIn("/fr/events/", events_url)
        self.assertIsNotNone(events_url)


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class WelcomeEmailI18nTests(SiteTestMixin, TestCase):
    """Test welcome email URLs are correctly generated."""

    def setUp(self):
        from crush_lu.models import CrushProfile
        from django.test import RequestFactory

        self.factory = RequestFactory()
        self.request = self.factory.get("/en/")
        self.request.META["HTTP_HOST"] = "crush.lu"
        self.request.META["wsgi.url_scheme"] = "https"

        self.user = User.objects.create_user(
            username="welcome@test.com",
            email="welcome@test.com",
            password="testpass123",
            first_name="Welcome",
        )

        # New users may not have a profile yet, so test default behavior
        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=False,
            preferred_language="de",
        )

    def test_welcome_email_profile_url_has_language_prefix(self):
        """Test welcome email profile URL has language prefix."""
        from crush_lu.email_helpers import get_user_language_url

        profile_url = get_user_language_url(
            self.user, "crush_lu:create_profile", self.request
        )

        self.assertIn("/de/create-profile/", profile_url)

    def test_welcome_email_how_it_works_url_has_language_prefix(self):
        """Test welcome email how-it-works URL has language prefix."""
        from crush_lu.email_helpers import get_user_language_url

        how_it_works_url = get_user_language_url(
            self.user, "crush_lu:how_it_works", self.request
        )

        self.assertIn("/de/how-it-works/", how_it_works_url)
