"""Which crush.lu links Android opens in the app.

Signing in happens in the phone's browser, so every address on the way must stay
there. Until 1.0.6 the app claimed the whole site: Android handed it the return
address of Google, Facebook or LuxID, the WebView knew nothing of that sign-in,
and the member got a 401.

Linking LuxID begins in the WebView instead, so then the same address must open
in the app. The AccountLinkReturn alias claims it, only while a link is under way.
"""

from pathlib import Path
import re
import unittest
from xml.etree import ElementTree

MAIN = Path(__file__).parents[1] / "app" / "src" / "main"
MAIN_ACTIVITY = MAIN / "java" / "lu" / "crush" / "app" / "MainActivity.java"
ANDROID = "{http://schemas.android.com/apk/res/android}"

SITE = {"scheme": "https", "host": "${appHost}"}
CALLBACKS = (
    "/accounts/google/login/callback/",
    "/accounts/facebook/login/callback/",
    "/accounts/microsoft/login/callback/",
    "/accounts/apple/login/callback/",
    "/accounts/apple/login/callback/finish/",
    "/accounts/luxid/login/callback/",
    "/accounts/oidc/luxid/login/callback/",
)


def site_links(component):
    """The addresses of the site that an activity or alias claims."""
    (links,) = (
        [
            {key.removeprefix(ANDROID): value for key, value in data.attrib.items()}
            for data in node.iter("data")
        ]
        for node in component.iter("intent-filter")
        if any(data.get(f"{ANDROID}scheme") == "https" for data in node.iter("data"))
    )
    return links


def claims(links, path):
    """Android's reading of a filter: any of its paths is enough."""
    for data in links:
        if data.get("path") == path:
            return True
        if "pathPrefix" in data and path.startswith(data["pathPrefix"]):
            return True
        # Only "." and ".*" are used, which mean the same in both.
        if "pathPattern" in data and re.fullmatch(data["pathPattern"], path):
            return True
    return False


class AppLinksTests(unittest.TestCase):
    def setUp(self):
        manifest = ElementTree.parse(MAIN / "AndroidManifest.xml")
        (activity,) = manifest.iter("activity")
        (self.alias,) = manifest.iter("activity-alias")
        self.app = site_links(activity)
        self.while_linking = site_links(self.alias)
        self.activity = MAIN_ACTIVITY.read_text(encoding="utf-8")

    def test_filters_name_paths(self):
        """Without any path, Android would open every address of the site."""
        for links in (self.app, self.while_linking):
            site, *paths = links
            self.assertEqual(site, SITE)
            self.assertTrue(paths)
            for data in paths:
                ((attribute, value),) = data.items()
                if attribute == "pathPattern":
                    self.assertRegex(value, r"^/\.\./([a-z0-9-]+/\.\*)?$")
                elif attribute == "pathPrefix":
                    self.assertRegex(value, r"^/([a-z0-9-]+/)+$")
                else:
                    self.assertEqual(data, {"path": "/"})

    def test_signing_in_stays_in_the_browser(self):
        localized = (
            "login",
            "logout",
            "signup",
            "oauth/landing",
            "onboarding",
            "welcome",
            "create-profile",
            "consent/confirm",
            "invite/code",
        )
        for path in (
            *CALLBACKS,
            "/accounts/login/",
            "/accounts/google/login/",
            "/accounts/luxid/login/",
            "/oauth/landing/",
            "/profile/",
            "/api/auth/status/",
            "/api/mobile/android/auth/handoff/",
            "/api/mobile/android/auth/complete/code/",
            "/coach-playground/sso/callback/",
            *(f"/{code}/{name}/" for code in ("en", "de", "fr") for name in localized),
        ):
            with self.subTest(path):
                self.assertFalse(claims(self.app, path))

    def test_other_links_still_open_in_the_app(self):
        for path in (
            "/",
            "/en/",
            "/de/dashboard/",
            "/fr/events/36/",
            "/en/events/36/quiz/",
            "/events/36/",
            "/cache/code/",
            "/fr/crush-connect/",
            "/en/id/account/",
            "/de/my-events/",
            "/en/coach/events/36/",
            "/en/payments/mollie/return/",
            "/payments/mollie/return/",
            "/c/token/",
            # Sent by email; neither needs the browser that asked for it.
            "/accounts/confirm-email/key/",
            "/accounts/password/reset/key/1-abc/",
        ):
            with self.subTest(path):
                self.assertTrue(claims(self.app, path))

    def test_a_provider_returns_to_the_app_only_while_linking(self):
        self.assertEqual(self.alias.get(f"{ANDROID}enabled"), "false")
        self.assertEqual(self.alias.get(f"{ANDROID}targetActivity"), ".MainActivity")
        for path in CALLBACKS:
            with self.subTest(path):
                self.assertTrue(claims(self.while_linking, path))
        name = self.alias.get(f"{ANDROID}name")
        self.assertIn(f'"lu.crush.app{name}"', self.activity)

    def _body(self, start, end):
        start = self.activity.index(start)
        return self.activity[start : self.activity.index(end, start)]

    def test_signing_in_takes_the_return_address_from_the_app(self):
        body = self._body(
            "private boolean startNativeAuth()", "private String resolveBrowserPackage"
        )
        self.assertLess(
            body.index("setAccountLinkReturn(false)"), body.index("launchUrl(")
        )
        # Nor may a link that was given up catch a later sign-in.
        self.assertIn(
            "setAccountLinkReturn(false)",
            self._body("void onCreate(", "void onNewIntent("),
        )

    def test_linking_brings_the_return_address_to_the_app(self):
        body = self._body("private boolean handleNavigation(", "void registerFcmToken")
        # Sign-ins have left for the browser before this point.
        self.assertLess(
            body.index("shouldStartNativeAuth(uri)"), body.index("isAccountLink(uri)")
        )
        self.assertRegex(
            body,
            r"if \(isAccountLink\(uri\)\) \{\s+setAccountLinkReturn\(true\);\s+\}"
            r"\s+openExternal\(uri\);",
        )
        self.assertEqual(self.activity.count("setAccountLinkReturn(true)"), 1)


if __name__ == "__main__":
    unittest.main()
