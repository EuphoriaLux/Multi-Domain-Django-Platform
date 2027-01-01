"""LuxID phone linking must stay separate from the sign-in flow."""

from types import SimpleNamespace
from unittest.mock import patch

from allauth.core import context as allauth_context
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.base import AuthError
from django.contrib import messages
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.utils import translation

from azureproject.adapters import MultiDomainSocialAccountAdapter
from crush_lu.providers.luxid.provider import LuxIDProvider
from crush_lu.providers.luxid.views import LuxIDOAuth2Adapter, oauth2_callback


@override_settings(ALLOWED_HOSTS=["crush.lu", "power-up.lu"])
class LuxIDPhoneReturnTests(SimpleTestCase):
    phone = "/fr/onboarding/phone/"

    def _request(self, error="access_denied", host="crush.lu"):
        # Try to smuggle a valid destination through the callback itself.
        request = RequestFactory().get(
            "/accounts/luxid/login/callback/",
            {
                "error": error,
                "error_description": "private provider detail",
                "state": "opaque-state-id",
                "next": self.phone,
                "process": "connect",
            },
            HTTP_HOST=host,
        )
        request.user = SimpleNamespace(is_authenticated=True)
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def _callback(self, request, state):
        # Run the actual allauth callback. Only provider configuration and
        # the already validated, single-use state are synthetic.
        provider = LuxIDProvider(request, app=SocialApp(provider="luxid"))
        with (
            allauth_context.request_context(request),
            patch.object(LuxIDOAuth2Adapter, "get_provider", return_value=provider),
            patch(
                "allauth.socialaccount.providers.oauth2.views.statekit.unstash_state",
                return_value=state,
            ) as recover,
        ):
            response = oauth2_callback(request)
        recover.assert_called_once()
        return response

    def test_cancel_and_provider_error_return_to_original_language(self):
        for error, level in (
            ("access_denied", messages.INFO),
            ("temporarily_unavailable", messages.WARNING),
        ):
            with self.subTest(error=error), translation.override("en"):
                request = self._request(error)
                messages.info(request, "existing message")
                response = self._callback(
                    request, {"process": "connect", "next": self.phone}
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, self.phone)
                previous, feedback = list(messages.get_messages(request))
                self.assertEqual(str(previous), "existing message")
                self.assertEqual(feedback.level, level)
                self.assertIn("LuxID", str(feedback))
                self.assertNotIn("private provider detail", str(feedback))

    def test_cancel_requires_exact_local_phone_path_in_recovered_state(self):
        for target in (
            None,
            "/en/onboarding/",
            "/xx/onboarding/phone/",
            "/fr/onboarding/phone",
            self.phone + "?next=/admin/",
            self.phone + "#fragment",
            "//example.org" + self.phone,
            "https://crush.lu" + self.phone,
            "https://example.org" + self.phone,
        ):
            with self.subTest(target=target):
                request = self._request()
                response = self._callback(
                    request, {"process": "connect", "next": target}
                )
                self.assertTrue(response.url.endswith("/login/"))

    def test_unrelated_cancellations_keep_the_login_return(self):
        for provider, process, authenticated in (
            ("luxid", "login", True),
            ("luxid", "connect", False),
            ("google", "connect", True),
            (SimpleNamespace(id="openid_connect", sub_id="other"), "connect", True),
        ):
            request = self._request()
            if not authenticated:
                request.user = AnonymousUser()
            with self.subTest(
                provider=provider, process=process, signed_in=authenticated
            ):
                with self.assertRaises(ImmediateHttpResponse) as caught:
                    MultiDomainSocialAccountAdapter().on_authentication_error(
                        request,
                        provider,
                        error=AuthError.CANCELLED,
                        extra_context={
                            "state": {"process": process, "next": self.phone}
                        },
                    )
                self.assertTrue(caught.exception.response.url.endswith("/login/"))

    def test_invalid_state_security_errors_and_other_sites_keep_default_handling(self):
        valid = {"state": {"process": "connect", "next": self.phone}}
        for host, context, exception in (
            ("crush.lu", {"state_id": "unrecognized"}, None),
            ("crush.lu", None, None),
            ("crush.lu", valid, PermissionDenied()),
            ("power-up.lu", valid, None),
        ):
            with self.subTest(host=host, context=context, exception=exception):
                request = self._request("server_error", host)
                result = MultiDomainSocialAccountAdapter().on_authentication_error(
                    request,
                    "luxid",
                    error=AuthError.UNKNOWN,
                    exception=exception,
                    extra_context=context,
                )
                self.assertIsNone(result)
                self.assertFalse(list(messages.get_messages(request)))
