"""Signing out of a native app also ends the browser login it came from.

The apps sign in through the phone's browser (``mobile_auth``, ``native_auth``):
the member logs in there, and a one-time code carries that login into the app's
own session. The browser keeps its session. Signing out in the app used to end
only the app's one, so the next tap on Login found the browser still signed in
and went straight back into the same account without a password, whoever was
holding the phone.

So a session made from a code remembers which session issued it, and ending the
first ends the second. That is also true when the member was already signed in
to crush.lu in that browser before opening the app: the app cannot offer a real
sign-out while that login stays.

The issuing session's key travels with the code, server-side only. It lives in
the cache, like the coach sign-in time in ``native_staging``: if the cache loses
it, sign-out falls back to ending the app's session alone.
"""

import hashlib
import logging
from importlib import import_module

from django.conf import settings
from django.contrib.auth import SESSION_KEY as AUTH_USER_SESSION_KEY
from django.core.cache import cache

logger = logging.getLogger(__name__)

ISSUER_SESSION_KEY = "native_auth_issuer_session"

# browser -> app is one step. The bound only stops a loop.
_MAX_STEPS = 3


def _cache_key(code):
    return f"native-auth:issuer:{hashlib.sha256(code.encode()).hexdigest()}"


def remember_issuer(request, code, timeout):
    """Keep the session that issued ``code`` until the code is redeemed."""
    session = getattr(request, "session", None)
    if session is not None and session.session_key:
        cache.set(_cache_key(code), session.session_key, timeout=timeout)


def link_issuer(request, code):
    """Tie the session just made from ``code`` to the one that issued it."""
    key = _cache_key(code)
    issuer = cache.get(key)
    cache.delete(key)
    if issuer and issuer != request.session.session_key:
        request.session[ISSUER_SESSION_KEY] = issuer


def end_issuing_sessions(request, user):
    """End the sessions this one came from, as long as they are ``user``'s."""
    if user is None or not hasattr(request, "session"):
        return
    session_store = import_module(settings.SESSION_ENGINE).SessionStore
    key = request.session.get(ISSUER_SESSION_KEY)
    for _step in range(_MAX_STEPS):
        if not key:
            return
        issuer = session_store(session_key=key)
        # Somebody else may have signed in there since. That login is not ours.
        if issuer.get(AUTH_USER_SESSION_KEY) != str(user.pk):
            return
        next_key = issuer.get(ISSUER_SESSION_KEY)
        issuer.delete(key)
        logger.info(
            "[NATIVE-AUTH] app sign-out ended its login session user=%s", user.pk
        )
        key = next_key
