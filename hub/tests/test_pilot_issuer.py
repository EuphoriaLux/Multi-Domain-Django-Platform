import base64
import hashlib
import json
import secrets
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from django.http import Http404
from django.test import RequestFactory, SimpleTestCase, override_settings

from azureproject import hub_pilot_sso as issuer


@override_settings(
    DEBUG=False,
    ALLOWED_HOSTS=["crush.lu"],
    HUB_PILOT_ISSUER=True,
    HUB_PILOT_STAFF_IDS={"42"},
    HUB_PILOT_EXCHANGE_KEY=secrets.token_urlsafe(48),
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class TestPilotIssuer(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory(HTTP_HOST="crush.lu")
        self.verifier = secrets.token_urlsafe(32)
        digest = hashlib.sha256(self.verifier.encode()).digest()
        self.request = self.factory.get(
            "/api/auth/hub-pilot/authorize/",
            {
                "state": secrets.token_urlsafe(32),
                "challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
            },
            secure=True,
        )
        self.request.user = SimpleNamespace(
            pk=42, is_authenticated=True, is_staff=True, is_active=True
        )

    @override_settings(HUB_PILOT_ISSUER=False)
    def test_disabled(self):
        with self.assertRaises(Http404):
            issuer.authorize(self.request)

    def test_staff_allowlist(self):
        self.request.user.pk = 43
        self.assertEqual(issuer.authorize(self.request).status_code, 403)

    def test_exchange_once(self):
        from django.conf import settings

        url = urlsplit(issuer.authorize(self.request).url)
        self.assertEqual(url._replace(fragment="").geturl(), issuer.CALLBACK)
        proof = dict(parse_qsl(url.fragment), verifier=self.verifier)

        def redeem():
            return issuer.exchange(
                self.factory.post(
                    "/api/auth/hub-pilot/exchange/",
                    proof,
                    secure=True,
                    content_type="application/json",
                    HTTP_AUTHORIZATION="Bearer " + settings.HUB_PILOT_EXCHANGE_KEY,
                )
            )

        with patch.object(issuer, "get_user_model") as model:
            model.return_value.objects.filter.return_value.first.return_value = (
                self.request.user
            )
            claims = json.loads(redeem().content)
            self.assertEqual(set(claims), {"sub", "aud", "iss", "state"})
            self.assertEqual(claims["sub"], "42")
            self.assertEqual(redeem().status_code, 401)
