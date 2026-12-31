"""Keeps Facebook's sign-in page in the browser on Android phones.

The Facebook app owns every address of facebook.com on Android. When "Continue"
on ``/accounts/facebook/login/`` answers with a redirect to Facebook's sign-in
page, Chrome hands that page to the Facebook app, which shows its feed: the
sign-in never comes back (Tom, 2026-12-31). iPhones are not affected, because
Facebook leaves its sign-in page out of the links that its iPhone app opens.

A page can't switch that off, but Chrome never leaves the browser for the
``browser_fallback_url`` of an ``intent:`` address, nor for the redirects that
follow it. So the redirect names an app that can't open the page (ours) and
gives Facebook's page as the fallback. Naming Chrome's own package instead does
not work: the Facebook app still opens. Both tried with Chrome 113 and 133.

The price: if Facebook sends the member back without a tap on its page, Chrome
does not open our app for ``crushlu://`` either. ``android_auth_handoff`` then
answers with a page that has a button (``stayed_in_browser``).
"""

import re
import time
from urllib.parse import quote, urlsplit

from allauth.socialaccount.providers.facebook.views import oauth2_login
from django.http import HttpResponseRedirect

SESSION_KEY = "facebook_in_browser_until"
MAX_AGE_SECONDS = 10 * 60

# An Android package that never claims facebook.com and that nobody else can
# publish: our own.
_PACKAGE = "lu.crush.app"

# Chrome itself, and browsers that send exactly its name. Others add their own
# at the end or, inside apps, "; wv" in the brackets. They keep the ordinary
# redirect: Samsung Internet is reported to stop at an ``intent:`` address that
# no app opens, and views inside apps can't open one at all.
_ANDROID_CHROME = re.compile(
    r"Mozilla/5\.0 \(Linux; Android (?:(?!; wv)[^()])*\) AppleWebKit/[\d.]+ "
    r"\(KHTML, like Gecko\) Chrome/[\d.]+ (?:Mobile )?Safari/[\d.]+"
)


class _IntentRedirect(HttpResponseRedirect):
    allowed_schemes = ["intent"]


def _in_browser(url):
    """The address that makes Chrome open ``url`` itself."""
    target = urlsplit(url)
    path = url.split("://", 1)[1].replace("#", "%23")
    return (
        f"intent://{path}#Intent;scheme={target.scheme};package={_PACKAGE};"
        f"S.browser_fallback_url={quote(url, safe='')};end"
    )


def facebook_login(request):
    """allauth's view, with Facebook's page kept in the browser on Android."""
    response = oauth2_login(request)
    url = response.get("Location", "")
    if not (
        response.status_code == 302
        and url.startswith("https://www.facebook.com/")
        and _ANDROID_CHROME.fullmatch(request.headers.get("User-Agent", ""))
    ):
        return response
    request.session[SESSION_KEY] = time.time() + MAX_AGE_SECONDS
    return _IntentRedirect(_in_browser(url))


def stayed_in_browser(request):
    """True once, right after a sign-in that ``facebook_login`` kept there."""
    return time.time() < request.session.pop(SESSION_KEY, 0)
