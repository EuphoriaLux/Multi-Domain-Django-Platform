"""Which crush.lu links Android opens in the Flutter app.

Signing in happens in the phone's browser. Every address on the way must stay
there: opened in the app, it finds no sign-in to finish, and the member is stuck
("no_pending_sign_in").
"""

import re
from pathlib import Path
from xml.etree import ElementTree

import pytest
from django.conf import settings
from django.urls import URLResolver, get_resolver
from django.urls.resolvers import LocalePrefixPattern

MANIFEST = Path(settings.BASE_DIR) / (
    "mobile/app/android/app/src/main/AndroidManifest.xml"
)
ANDROID = "{http://schemas.android.com/apk/res/android}"

# Sections that stay in the browser, or that no member gets a link to.
SIGN_IN = {
    "login",
    "logout",
    "signup",
    "oauth",
    "oauth-complete",
    "onboarding",
    "welcome",
    "create-profile",
    "profile-submitted",
    "pre-screening",
    "consent",
    # Somebody new comes in here, and signs up in the same browser.
    "invite",
    "r",
}
BROWSER = {
    "about",
    "changelog",
    "child-safety-standards",
    "compatibility",
    "crush-coach",
    "data-deletion",
    "facebook",
    "how-it-works",
    "members",
    # Only leads on to /connections/, which the app opens.
    "my-connections",
    "privacy-policy",
    "quiz-night",
    "single-parents-night",
    "speed-dating",
    "support",
    "terms-of-service",
    "unsubscribe",
    "women-1-year",
}
NOT_FOR_MEMBERS = {
    "api",
    "coach",
    "dev",
    "media",
    "playground",
    "pwa-debug",
    # The screens of a venue.
    "quiz",
    "test-upstair",
    "video-call",
    "voting-demo",
}


def _app_link_filter():
    (links,) = (
        node
        for node in ElementTree.parse(MANIFEST).iter("intent-filter")
        if node.get(f"{ANDROID}autoVerify") == "true"
    )
    return [
        {key.removeprefix(ANDROID): value for key, value in data.attrib.items()}
        for data in links.iter("data")
    ]


def _opens_in_app(path):
    """Android's reading of the filter: any of its paths is enough."""
    for data in _app_link_filter():
        if "path" in data and path == data["path"]:
            return True
        if "pathPrefix" in data and path.startswith(data["pathPrefix"]):
            return True
        # Only "." and ".*" are used, which mean the same in both.
        if "pathPattern" in data and re.fullmatch(data["pathPattern"], path):
            return True
    return False


def _sections(patterns):
    """The first part of every address below ``patterns``."""
    found = set()
    for entry in patterns:
        first = str(entry.pattern).lstrip("^").partition("/")[0]
        if first:
            found.add(first)
        elif isinstance(entry, URLResolver):
            found |= _sections(entry.url_patterns)
    return found


def test_the_filter_names_paths_only():
    """Without any path, Android would open every address of the host."""
    host, *paths = _app_link_filter()
    assert host == {"host": "${appHost}", "scheme": "https"}
    assert paths
    for data in paths:
        ((kind, value),) = data.items()
        assert kind in {"path", "pathPrefix", "pathPattern"}
        if kind == "pathPattern":
            assert re.fullmatch(r"/\.\./([a-z0-9-]+/\.\*)?", value), value
        elif kind == "pathPrefix":
            assert re.fullmatch(r"/[a-z0-9-]+/", value), value


@pytest.mark.parametrize(
    "path",
    [
        "/accounts/login/",
        "/accounts/google/login/callback/",
        "/accounts/facebook/login/callback/",
        "/accounts/apple/login/callback/finish/",
        "/accounts/luxid/login/?process=connect",
        "/accounts/luxid/login/callback/",
        "/accounts/confirm-email/key/",
        "/accounts/password/reset/key/1-abc/",
        "/api/auth/spa-callback/",
        "/api/mobile/android/auth/handoff/",
        "/api/mobile/android/auth/complete/code/",
        "/coach-playground/sso/start/",
        "/coach-playground/sso/callback/",
        "/profile/",
        "/r/CODE/",
        "/c/token/",
        "/wallet/apple/pass/",
        "/admin/",
        "/crush-admin/",
        "/static/crush_lu/app.css",
        *(
            f"/{code}/{name}/"
            for code in ("en", "fr", "de")
            for name in sorted(SIGN_IN)
        ),
        "/en/oauth/landing/",
        "/de/invite/code/",
        "/en/coach/dashboard/",
    ],
)
def test_signing_in_stays_in_the_browser(path):
    assert not _opens_in_app(path)


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/en/",
        "/de/dashboard/",
        "/fr/events/",
        "/en/events/36/",
        "/en/events/36/ticket/",
        "/en/events/36/quiz/",
        "/events/36/",
        "/cache/code/",
        "/fr/crush-connect/",
        "/en/id/account/",
        "/de/my-events/",
        "/en/payments/mollie/return/",
        "/payments/mollie/return/",
    ],
)
def test_links_for_members_open_in_the_app(path):
    assert _opens_in_app(path)


@pytest.mark.urls("azureproject.urls_crush")
def test_every_section_of_the_site_has_its_place():
    """A new section must be added to the manifest or to one of the lists above."""
    (localized,) = (
        entry
        for entry in get_resolver("azureproject.urls_crush").url_patterns
        if isinstance(entry.pattern, LocalePrefixPattern)
    )
    sections = _sections(localized.url_patterns)
    in_app = {
        match[1]
        for data in _app_link_filter()
        if (match := re.fullmatch(r"/\.\./(.+)/\.\*", data.get("pathPattern", "")))
    }
    browser = SIGN_IN | BROWSER | NOT_FOR_MEMBERS
    assert not in_app & browser
    assert sections - in_app - browser == set(), "decide where these open"
    assert (in_app | browser) - sections == set(), "these are no longer addresses"
