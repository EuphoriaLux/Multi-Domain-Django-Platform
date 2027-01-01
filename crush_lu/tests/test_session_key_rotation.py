"""Members stay signed in when SECRET_KEY is replaced.

Django accepts a session signed under a key in SECRET_KEY_FALLBACKS, but it
gives that session a new id and deletes the old one. Of two requests sent
together, the second then carries a deleted id and its answer removes the
cookie. Channels never looks at the fallbacks and deletes the session outright.
See azureproject/session_auth.py.
"""

import asyncio
from unittest import mock

from asgiref.sync import async_to_sync
from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY, get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase, override_settings

from crush_lu.models import UserDataConsent

User = get_user_model()

OLD_KEY = "old-signing-key-simulated-for-this-test"
NEW_KEY = "new-signing-key-simulated-for-this-test"
COOKIE = settings.SESSION_COOKIE_NAME
APP_HOME = "/api/app/v1/home/"

rotated = override_settings(SECRET_KEY=NEW_KEY, SECRET_KEY_FALLBACKS=[OLD_KEY])
old_key_retired = override_settings(SECRET_KEY=NEW_KEY, SECRET_KEY_FALLBACKS=[])


class SessionSignedWithTheOldKey(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            username="rotation@example.com",
            email="rotation@example.com",
            password="pass12345",
        )
        self.old_cookie = self._sign_in()

    def _sign_in(self):
        with override_settings(SECRET_KEY=OLD_KEY, SECRET_KEY_FALLBACKS=[]):
            client = Client()
            client.force_login(self.user)
            return client.cookies[COOKIE].value


class WebRequestTests(SessionSignedWithTheOldKey):
    def _request(self, cookie):
        """One page load by a phone that still holds ``cookie``."""
        client = Client()
        client.cookies[COOKIE] = cookie
        response = client.get("/en/events/", HTTP_HOST="crush.lu")
        return response.wsgi_request.user, response.cookies.get(COOKIE)

    @rotated
    def test_two_requests_with_the_same_cookie_both_stay_signed_in(self):
        for _ in range(2):
            user, cookie = self._request(self.old_cookie)
            self.assertEqual(user.pk, self.user.pk)
            if cookie is not None:
                self.assertEqual(cookie.value, self.old_cookie)

    @rotated
    @override_settings(MEMBER_APP_API_ENABLED=True)
    def test_the_app_gets_no_401_for_two_requests_at_once(self):
        UserDataConsent.objects.update_or_create(
            user=self.user, defaults={"crushlu_consent_given": True}
        )
        for _ in range(2):
            app = Client(HTTP_USER_AGENT="CrushLUAndroid/2.0", HTTP_HOST="crush.lu")
            app.cookies[COOKIE] = self.old_cookie
            response = app.get(APP_HOME)
            self.assertEqual(response.status_code, 200, response.content)
            cookie = response.cookies.get(COOKIE)
            if cookie is not None:
                self.assertEqual(cookie.value, self.old_cookie)

    def test_a_visit_moves_the_session_to_the_new_key(self):
        with rotated:
            self._request(self.old_cookie)
        with old_key_retired:
            user, _cookie = self._request(self.old_cookie)
        self.assertEqual(user.pk, self.user.pk)

    @old_key_retired
    def test_signed_out_once_the_old_key_is_retired(self):
        user, _cookie = self._request(self.old_cookie)
        self.assertFalse(user.is_authenticated)

    @rotated
    def test_a_password_change_still_ends_the_session(self):
        self.user.set_password("another12345")
        self.user.save()
        user, _cookie = self._request(self.old_cookie)
        self.assertFalse(user.is_authenticated)
        self.assertFalse(Session.objects.filter(pk=self.old_cookie).exists())


class SessionIdTests(SessionSignedWithTheOldKey):
    """Only the check of an existing session keeps the id. Signing in rotates it."""

    def _through_the_middleware(self, view):
        from django.contrib.sessions.middleware import SessionMiddleware

        from azureproject.session_auth import AuthenticationMiddleware

        request = RequestFactory().get("/")
        request.COOKIES[COOKIE] = self.old_cookie
        SessionMiddleware(AuthenticationMiddleware(view))(request)
        return request

    @rotated
    def test_the_id_can_still_be_rotated_afterwards(self):
        def view(request):
            self.assertEqual(request.user.pk, self.user.pk)
            self.assertEqual(request.session.session_key, self.old_cookie)
            request.session.cycle_key()
            return HttpResponse()

        request = self._through_the_middleware(view)
        self.assertNotEqual(request.session.session_key, self.old_cookie)
        self.assertFalse(Session.objects.filter(pk=self.old_cookie).exists())

    @rotated
    def test_async_views_keep_the_id_too(self):
        def view(request):
            user = async_to_sync(request.auser)()
            self.assertEqual(user.pk, self.user.pk)
            self.assertEqual(request.session.session_key, self.old_cookie)
            return HttpResponse()

        self._through_the_middleware(view)


class WebSocketTests(SessionSignedWithTheOldKey):
    """A page left open reconnects by itself, before any web request."""

    def _connect(self, cookie=None):
        from azureproject.session_auth import WebSocketAuthStack

        seen = {}

        async def inner(scope, receive, send):
            seen["user"] = scope["user"]

        async def receive():
            await asyncio.Event().wait()

        async def send(message):
            pass

        headers = [(b"cookie", f"{COOKIE}={cookie}".encode())] if cookie else []
        scope = {"type": "websocket", "path": "/ws/", "headers": headers}
        # database_sync_to_async would close the test transaction's connection.
        with mock.patch("channels.db.close_old_connections", lambda *a, **kw: None):
            async_to_sync(WebSocketAuthStack(inner))(scope, receive, send)
        return seen["user"]

    @rotated
    def test_stays_signed_in_and_leaves_the_stored_session_alone(self):
        before = Session.objects.get(pk=self.old_cookie).session_data
        self.assertEqual(self._connect(self.old_cookie).pk, self.user.pk)
        self.assertEqual(Session.objects.get(pk=self.old_cookie).session_data, before)

    @old_key_retired
    def test_signed_out_once_the_old_key_is_retired(self):
        self.assertFalse(self._connect(self.old_cookie).is_authenticated)

    @rotated
    def test_a_password_change_still_ends_the_session(self):
        self.user.set_password("another12345")
        self.user.save()
        self.assertFalse(self._connect(self.old_cookie).is_authenticated)

    @rotated
    def test_a_forged_signature_is_refused(self):
        from importlib import import_module

        store = import_module(settings.SESSION_ENGINE).SessionStore(self.old_cookie)
        store[HASH_SESSION_KEY] = "0" * 64
        store.save()
        self.assertFalse(self._connect(self.old_cookie).is_authenticated)

    @rotated
    def test_a_visitor_without_a_session_costs_no_query(self):
        with self.assertNumQueries(0):
            self.assertFalse(self._connect().is_authenticated)


def test_the_site_uses_both():
    from channels.auth import AuthMiddleware

    from azureproject import asgi
    from azureproject.session_auth import FallbackKeyMiddleware

    assert "azureproject.session_auth.AuthenticationMiddleware" in settings.MIDDLEWARE
    chain, app = [], asgi._websocket_app
    while app is not None:
        chain.append(type(app))
        app = getattr(app, "inner", None) or getattr(app, "application", None)
    assert chain.index(FallbackKeyMiddleware) < chain.index(AuthMiddleware)
