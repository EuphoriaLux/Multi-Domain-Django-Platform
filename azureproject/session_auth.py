"""Keep members signed in when SECRET_KEY changes.

Every session carries a hash made with SECRET_KEY. After the key is replaced,
a hash made with a key in SECRET_KEY_FALLBACKS is still accepted, with two
gaps that are closed here:

* Django (``django.contrib.auth.get_user``) then gives the session a new id
  and deletes the old one. A browser or the app often sends several requests
  at once: the first gets the new id, the others arrive with the deleted one
  and their answers remove the session cookie, which signs the member out.
  Here the hash is renewed under the same id.
* Channels (``channels.auth.get_user``) ignores the fallbacks and deletes the
  session. A page left open reconnects its WebSocket by itself, so that would
  sign the member out everywhere.

Everything else is unchanged: a hash no configured key can make (password
changed, old key retired) still ends the session, and signing in still gives
the session a new id.
"""

from functools import partial

from channels.auth import AuthMiddleware
from channels.db import database_sync_to_async
from channels.sessions import CookieMiddleware, SessionMiddleware
from django.conf import settings
from django.contrib import auth
from django.contrib.auth import middleware as django_middleware
from django.utils.crypto import constant_time_compare
from django.utils.functional import SimpleLazyObject


def _keep_id():
    """Stands in for ``session.cycle_key`` during Django's check."""


async def _akeep_id():
    """Stands in for ``session.acycle_key`` during Django's check."""


def get_user(request):
    if not hasattr(request, "_cached_user"):
        session = request.session
        session.cycle_key = _keep_id
        try:
            request._cached_user = auth.get_user(request)
        finally:
            session.__dict__.pop("cycle_key", None)
    return request._cached_user


async def auser(request):
    if not hasattr(request, "_acached_user"):
        session = request.session
        session.acycle_key = _akeep_id
        try:
            request._acached_user = await auth.aget_user(request)
        finally:
            session.__dict__.pop("acycle_key", None)
    return request._acached_user


class AuthenticationMiddleware(django_middleware.AuthenticationMiddleware):
    def process_request(self, request):
        super().process_request(request)
        request.user = SimpleLazyObject(lambda: get_user(request))
        request.auser = partial(auser, request)


@database_sync_to_async
def _accept_fallback_hash(session):
    """Renew a hash made with a fallback key, for this connection only.

    Channels does not save the session of a WebSocket. The stored session is
    renewed by the member's next web request.
    """
    session_hash = session.get(auth.HASH_SESSION_KEY)
    if not session_hash:
        return
    backend_path = session.get(auth.BACKEND_SESSION_KEY)
    user_id = session.get(auth.SESSION_KEY)
    if user_id is None or backend_path not in settings.AUTHENTICATION_BACKENDS:
        return  # Channels treats this session as signed out.
    user = auth.load_backend(backend_path).get_user(user_id)
    if user is None or not hasattr(user, "get_session_auth_fallback_hash"):
        return
    if any(
        constant_time_compare(session_hash, fallback)
        for fallback in user.get_session_auth_fallback_hash()
    ):
        session[auth.HASH_SESSION_KEY] = user.get_session_auth_hash()


class FallbackKeyMiddleware:
    """Goes between Channels' SessionMiddleware and its AuthMiddleware."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if settings.SECRET_KEY_FALLBACKS:
            await _accept_fallback_hash(scope["session"])
        return await self.inner(scope, receive, send)


def WebSocketAuthStack(inner):
    """Channels' ``AuthMiddlewareStack`` plus ``FallbackKeyMiddleware``."""
    return CookieMiddleware(
        SessionMiddleware(FallbackKeyMiddleware(AuthMiddleware(inner)))
    )
