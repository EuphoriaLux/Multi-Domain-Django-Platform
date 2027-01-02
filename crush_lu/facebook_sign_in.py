"""Signing in with Facebook on Android, in the browser and in our app.

**Our app** asks the Facebook app, which knows the member already, and gets a
token (``FacebookSignIn.kt``). ``sign_in_with_token`` checks it with Facebook and
signs in members who have an account. Everybody else goes on in the browser: new
members agree to the terms there.

**The browser** has to keep Facebook's sign-in page to itself. The Facebook app
owns every address of facebook.com on Android. When "Continue" on
``/accounts/facebook/login/`` answers with a redirect to Facebook's sign-in page,
Chrome hands that page to the Facebook app, which shows its feed: the sign-in
never comes back (Tom, 2026-12-31). iPhones are not affected, because Facebook
leaves its sign-in page out of the links that its iPhone app opens.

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

from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.helpers import complete_social_login
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers.facebook.views import oauth2_login
from django.conf import settings
from django.http import HttpResponseRedirect

from . import native_staging
from .ios_app_utils import is_ios_native_request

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
    return keep_in_browser(request, oauth2_login(request))


def keep_in_browser(request, response):
    """The start of a sign-in. Only Facebook's page needs help to stay there."""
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


def app_config(request):
    """What our Android app tells the Facebook app about itself, or None where
    Facebook sign-in through the Facebook app is not set up."""
    if (
        not settings.FACEBOOK_CLIENT_TOKEN
        or native_staging.enabled()
        or is_ios_native_request(request, include_source=False)
    ):
        return None
    try:
        app = get_adapter(request).get_app(request, "facebook")
    except SocialApp.DoesNotExist:
        return None
    return {"appId": app.client_id, "clientToken": settings.FACEBOOK_CLIENT_TOKEN}


def sign_in_with_token(request, access_token):
    """Sign in the member behind Facebook's token, as the website would.

    False if the browser has to do it: there is no account yet, or the website
    would stop on the way, for instance to have the email address confirmed.
    Raises ``ValidationError`` unless Facebook issued the token to our own app.
    """
    adapter = get_adapter(request)
    provider = adapter.get_provider(request, "facebook")
    login = provider.verify_token(request, {"access_token": access_token})
    account = SocialAccount.objects.filter(
        provider=login.account.provider, uid=login.account.uid
    )
    if not account.exists() and not adapter.authenticate_by_email(login):
        return False
    complete_social_login(request, login)
    # Only the website's way through a sign-in takes this out again.
    request.session.pop("oauth_provider", None)
    return request.user.is_authenticated
