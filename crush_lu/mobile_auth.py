"""Resuming the native-app auth handoff after a login inside the auth sheet.

The iOS/Android shells log in through a browser sheet
(ASWebAuthenticationSession / Custom Tab) opened at
``/api/mobile/<platform>/auth/handoff/``. The return trip to the app relies on
the ``?next=`` chain surviving every hop of the login flow; if the user wanders
off the happy path inside the sheet (signup page, language switch, browsing),
``next`` is lost and the sheet strands the user on the website while the app
never receives its ``crushlu://`` callback.

Two mechanisms carry the handoff through, in order of preference:

1. **The OAuth state** (``crush_lu.oauth_statekit``). When a provider login
   starts inside the sheet without a ``next``, the handoff URL is injected into
   the stashed state. That state is database-backed, so it survives the
   cross-browser and replayed-callback paths where the session does not, and it
   is bound to one specific OAuth flow rather than to the browser.

2. **A session flag** (this module), stashed by the handoff before it bounces
   to the login page. This is the fallback for logins with no OAuth state of
   their own — chiefly email/password logins inside the sheet.

The session flag is deliberately weak-tied: on iOS the sheet shares Safari's
cookie jar (``prefersEphemeralWebBrowserSession = false``), so the server
cannot tell "in the sheet" from "in Safari". An abandoned sheet therefore
leaves a flag behind that a later ordinary website login would otherwise pick
up, bouncing that user into the app. Two rules bound that blast radius:

* the flag only *fills in* a missing redirect — an explicit ``next`` always
  wins (see ``MultiDomainAccountAdapter.post_login``), and
* it is consumed the first time it is applied, so one stale flag can affect at
  most one login.
"""

import base64
import hashlib
import re
import time
from urllib.parse import parse_qs, urlencode, urlsplit

SESSION_KEY = "mobile_auth_handoff"

# Long enough for a real login inside the sheet (including a slow provider
# dance), short enough that an abandoned sheet stops mattering quickly. See
# the module docstring for why this cannot be tightened by binding instead.
MAX_AGE_SECONDS = 10 * 60

_HANDOFF_PREFIX = "/api/mobile/"
_HANDOFF_SUFFIX_PATH = "/auth/handoff/"

# PKCE (RFC 7636), S256 only. The member app sends the challenge into the
# browser sheet and keeps the verifier; the code that comes back is useless to
# another app listening on the same callback scheme. The older WebView shells
# send no challenge and keep working as before.
_CODE_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_CODE_VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}")


def is_code_challenge(value):
    return isinstance(value, str) and bool(_CODE_CHALLENGE_RE.fullmatch(value))


def challenge_for_verifier(verifier):
    """The S256 challenge of a well-formed verifier, else None."""
    if not isinstance(verifier, str) or not _CODE_VERIFIER_RE.fullmatch(verifier):
        return None
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def stash_mobile_handoff(request, platform, redirect_uri, code_challenge=""):
    """Remember that this browser session is a native-app auth sheet."""
    request.session[SESSION_KEY] = {
        "platform": platform,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "expires": time.time() + MAX_AGE_SECONDS,
    }


def handoff_url(platform, redirect_uri, code_challenge=""):
    """The relative URL that restarts the handoff for `platform`.

    A literal path, not a reverse(): the middleware swaps urlconf per host, so
    reverse("crush_lu:…") builds /crush/… paths that 404 under crush.lu.
    """
    params = {"redirect_uri": redirect_uri or ""}
    if code_challenge:
        params["code_challenge"] = code_challenge
    return f"{_HANDOFF_PREFIX}{platform}{_HANDOFF_SUFFIX_PATH}?{urlencode(params)}"


def _handoff_url(data):
    return handoff_url(
        data.get("platform", "ios"),
        data.get("redirect_uri", ""),
        data.get("code_challenge", ""),
    )


def peek_mobile_handoff_url(request):
    """Return the handoff URL to resume, or None if no fresh flag is set.

    Does not consume the flag — used where the caller may run more than once
    for the same flow (e.g. the OAuth landing page).
    """
    if not hasattr(request, "session"):
        return None
    data = request.session.get(SESSION_KEY)
    if not isinstance(data, dict):
        return None
    if time.time() > data.get("expires", 0):
        request.session.pop(SESSION_KEY, None)
        return None
    return _handoff_url(data)


def consume_mobile_handoff_url(request):
    """Return the handoff URL to resume and clear the flag.

    Used by ``post_login``: applying a stale flag at most once keeps an
    abandoned auth sheet from repeatedly hijacking later website logins.
    """
    url = peek_mobile_handoff_url(request)
    if url:
        clear_mobile_handoff(request)
    return url


def is_mobile_handoff_path(url):
    """True if ``url`` is one of our own relative handoff endpoints.

    Guards the OAuth-state path: only a URL this module could have produced is
    ever followed, so a crafted ``next`` cannot ride this route.
    """
    if not isinstance(url, str) or not url.startswith(_HANDOFF_PREFIX):
        return False
    path = url.split("?", 1)[0]
    if not path.endswith(_HANDOFF_SUFFIX_PATH):
        return False
    platform = path[len(_HANDOFF_PREFIX) : -len(_HANDOFF_SUFFIX_PATH)]
    return platform in ("ios", "android")


def restore_mobile_handoff_from_state(request, state):
    """Re-stash the session flag from a native-app handoff pinned in OAuth state.

    When the callback arrives with no usable session, the state is recovered
    from the database against a brand-new session that carries no handoff flag
    (see the module docstring). Restoring it keeps the rest of that request,
    including error and cancellation pages and the login page they redirect
    to, recognisable as the app's auth sheet (e.g. so no tracking tags or
    consent banner are served to it). Only a URL this module could have
    produced is honoured.
    """
    nxt = state.get("next") if isinstance(state, dict) else None
    if not hasattr(request, "session") or not is_mobile_handoff_path(nxt):
        return False
    parts = urlsplit(nxt)
    platform = parts.path[len(_HANDOFF_PREFIX) : -len(_HANDOFF_SUFFIX_PATH)]
    query = parse_qs(parts.query)
    redirect_uri = (query.get("redirect_uri") or [""])[0]
    code_challenge = (query.get("code_challenge") or [""])[0]
    # Dropping a malformed challenge would downgrade the sign-in to an unbound
    # code. Keep it: the handoff view refuses it.
    stash_mobile_handoff(request, platform, redirect_uri, code_challenge)
    return True


def clear_mobile_handoff(request):
    if hasattr(request, "session"):
        request.session.pop(SESSION_KEY, None)
