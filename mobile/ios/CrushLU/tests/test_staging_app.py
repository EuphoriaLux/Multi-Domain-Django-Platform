"""Verify that the TestFlight shell stays on its own site and callback."""

import plistlib
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).parents[1]
SOURCES = ROOT / "CrushLU"


class StagingAppTests(unittest.TestCase):
    def test_release_has_a_separate_target_and_push_only_permissions(self):
        project = (ROOT / "project.yml").read_text(encoding="utf-8")
        production, _, staging = project.partition("\n  CrushLUStaging:")
        self.assertIn("PRODUCT_BUNDLE_IDENTIFIER: lu.crush.app\n", production)
        self.assertNotIn("CRUSH_STAGING", production)
        self.assertIn("PRODUCT_BUNDLE_IDENTIFIER: lu.crush.app.staging\n", staging)
        self.assertIn(
            'SWIFT_ACTIVE_COMPILATION_CONDITIONS: "$(inherited) CRUSH_STAGING"', staging
        )
        self.assertIn("INFOPLIST_FILE: Staging/Info.plist", staging)
        self.assertIn("ASSETCATALOG_COMPILER_APPICON_NAME: AppIconStaging", staging)
        entitlement_path = "Staging/CrushLUStaging.entitlements"
        self.assertIn(f"CODE_SIGN_ENTITLEMENTS: {entitlement_path}", staging)
        self.assertEqual(
            plistlib.loads((ROOT / entitlement_path).read_bytes()),
            {"aps-environment": "production"},
        )

    def test_site_callback_and_build_identity_are_consistent(self):
        info = plistlib.loads((ROOT / "Staging/Info.plist").read_bytes())
        self.assertEqual(info["CrushBaseURL"], "https://test.crush.lu")
        schemes = info["CFBundleURLTypes"][0]["CFBundleURLSchemes"]
        self.assertEqual(schemes, ["crushluiosstaging"])
        state = (SOURCES / "ContentView.swift").read_text(encoding="utf-8")
        self.assertIn(
            '#if DEBUG || CRUSH_STAGING\n        return URL(string: "https://test.crush.lu")!',
            state,
        )
        self.assertIn("AppState.isAppOrigin(url) else { return }", state)
        view = (SOURCES / "CrushWebView.swift").read_text(encoding="utf-8")
        self.assertIn(
            "#if CRUSH_STAGING\n            return AppState.isAppOrigin(url)", view
        )
        self.assertIn(
            "#if CRUSH_STAGING\n            return host == AppState.baseURL.host", view
        )
        self.assertIn("CrushLUApp/", view)
        bridge = (SOURCES / "NativeBridge.swift").read_text(encoding="utf-8")
        self.assertIn(
            '#if CRUSH_STAGING\n    static let callbackScheme = "crushluiosstaging"',
            bridge,
        )
        self.assertIn('callbackScheme + "://auth"', bridge)
        self.assertIn("callbackURLScheme: Self.callbackScheme", bridge)
        self.assertIn(
            "SignInCallback.completionURL(from: callback, baseURL: AppState.baseURL, scheme: callbackScheme)",
            bridge,
        )
        self.assertIn("AppState.isAppOrigin(page)", bridge)
        self.assertIn("let bundleID = Bundle.main.bundleIdentifier", bridge)
        self.assertIn('"bundleId": bundleID', bridge)
        self.assertIn(
            '"appBuild": Bundle.main.infoDictionary?["CFBundleVersion"]', bridge
        )
        self.assertIn('#else\n        let apnsEnvironment = "production"', bridge)

    def test_native_sign_in_loads_one_request_on_return_and_can_retry(self):
        bridge = (SOURCES / "NativeBridge.swift").read_text(encoding="utf-8")
        finish = bridge.split("private func finish(", 1)[1].split("func start(", 1)[0]
        self.assertIn("DispatchQueue.main.async", finish)
        self.assertLess(
            finish.index("completion = nil"), finish.index("handler?(result)")
        )
        view = (SOURCES / "CrushWebView.swift").read_text(encoding="utf-8")
        handler = view.split("private func startNativeAuth(", 1)[1].split(
            "private func openExternal(", 1
        )[0]
        self.assertEqual(handler.count("self.appState.load(completeURL)"), 1)
        self.assertIn("self.load(self.appState.navigation)", handler)
        self.assertNotIn("NavigationRequest(", handler)
        self.assertIn("startNativeAuth(freshSession: true)", view)
        self.assertIn('path == "/coach-playground/sso/start/"', view)
        self.assertIn("case .invalidReply:", handler)

    @unittest.skipUnless(shutil.which("node"), "Runs the web view script in Node")
    def test_phone_link_keeps_the_signed_in_web_view(self):
        source = (SOURCES / "CrushWebView.swift").read_text(encoding="utf-8")
        route = source.split("if shouldStartNativeAuth(for: url)", 1)[0].split(
            'if navigationAction.request.httpMethod == "POST",', 1
        )[1]
        self.assertIn("navigationAction.targetFrame?.isMainFrame == true", route)
        self.assertIn("navigationAction.sourceFrame.isMainFrame", route)
        self.assertIn("isTrustedNativeOrigin(", route)
        self.assertIn("connectPhone(link, in: webView)", route)
        link = source.split("private func connectPhone(", 1)[1].split(
            "private func showPhoneLinkFailure", 1
        )[0]
        self.assertIn("in: .defaultClient", link)
        self.assertIn("self.appState.load(link.phoneURL)", link)
        self.assertIn("self.load(self.appState.navigation)", link)
        self.assertIn("case .phoneIncomplete:", link)
        self.assertNotIn("startNativeAuth(", link)
        script = link.split('let script = """', 1)[1].split('"""', 1)[0]
        probe = """
        const assert = require('node:assert/strict');
        const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
        const start = new AsyncFunction(
            'location', 'document', 'fetch', 'appOrigin', 'phonePath', 'language',
            require('node:fs').readFileSync(0, 'utf8')
        );
        const site = 'https://test.crush.lu';
        const phone = '/fr/onboarding/phone/';
        let requests = 0;
        async function run(origin, pathname, csrf, ok = true) {
            const document = {querySelector: () => csrf && {value: csrf}};
            return start({origin, pathname}, document, async (path, opts) => {
                requests++;
                assert.equal(path, '/api/mobile/ios/luxid/phone/');
                assert.equal(opts.method, 'POST');
                assert.equal(opts.mode, 'same-origin');
                assert.equal(opts.credentials, 'same-origin');
                assert.equal(opts.redirect, 'error');
                assert.equal(opts.headers['X-CSRFToken'], 'fixture');
                assert.deepEqual(JSON.parse(opts.body), {language: 'fr'});
                return {ok, json: async () => ({code: 'handoff'})};
            }, site, phone, 'fr');
        }
        (async () => {
            await run('https://crush.lu', phone, 'fixture');
            await run(site, '/fr/login/', 'fixture');
            await run(site, phone, '');
            assert.equal(requests, 0);
            assert.equal(await run(site, phone, 'fixture', false), null);
            assert.equal(await run(site, phone, 'fixture'), 'handoff');
            assert.equal(requests, 2);
        })().catch(error => { console.error(error); process.exit(1); });
        """
        subprocess.run(["node", "-e", probe], input=script, text=True, check=True)

    def test_notification_settings_link_requires_a_first_party_tap(self):
        view = (SOURCES / "CrushWebView.swift").read_text(encoding="utf-8")
        route = view.split('if url.absoluteString == "app-settings:" {', 1)[1].split(
            "#endif", 1
        )[0]
        self.assertIn("navigationAction.navigationType == .linkActivated", route)
        self.assertIn("navigationAction.sourceFrame.isMainFrame", route)
        self.assertIn(
            "isTrustedNativeOrigin(navigationAction.sourceFrame.securityOrigin)", route
        )
        self.assertIn("UIApplication.openNotificationSettingsURLString", route)
        self.assertIn("UIApplication.shared.open(settings)", route)
        self.assertNotIn("UIApplication.shared.open(url)", route)

    @unittest.skipUnless(
        shutil.which("node"), "Node.js is required to exercise the WKWebView script"
    )
    def test_registration_requires_the_live_staging_origin_authenticated_page_and_csrf(
        self,
    ):
        bridge = (SOURCES / "NativeBridge.swift").read_text(encoding="utf-8")
        script = bridge.split('let script = """', 1)[1].split('"""', 1)[0]
        probe = """
        const assert = require('node:assert/strict');
        const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
        const register = new AsyncFunction(
            'window', 'document', 'fetch', 'appOrigin', 'payload',
            require('node:fs').readFileSync(0, 'utf8')
        );
        const site = 'https://test.crush.lu';
        const payload = {deviceName: "Tom's iPhone", deviceToken: 'example'};
        const requests = [];
        async function run(origin, signedIn, csrf) {
            const document = {
                querySelector: selector =>
                    signedIn && selector === 'meta[name="crush-ios-session"][content="authenticated"]',
                getElementById: id => id === 'csrf-token-input' && {value: csrf}
            };
            const fetch = async (...args) => { requests.push(args); return {ok: true}; };
            return register({location: {origin}}, document, fetch, site, payload);
        }
        (async () => {
            await run('https://crush.lu', true, 'token');
            await run('https://test.crush.lu:8443', true, 'token');
            await run(site, false, 'token');
            await run(site, true, '');
            assert.equal(requests.length, 0);
            assert.equal(await run(site, true, 'token'), true);
            assert.equal(requests.length, 1);
            const [url, options] = requests[0];
            assert.equal(url, site + '/api/mobile/ios/devices/register/');
            assert.equal(options.method, 'POST');
            assert.equal(options.credentials, 'same-origin');
            assert.equal(options.mode, 'same-origin');
            assert.equal(options.redirect, 'error');
            assert.equal(options.headers['X-Crush-Client'], 'ios-app');
            assert.equal(options.headers['X-CSRFToken'], 'token');
            assert.deepEqual(JSON.parse(options.body), payload);
            delete payload.deviceToken;
            delete payload.deviceName;
            payload.deviceId = 'installed-device';
            await run('https://crush.lu', true, 'token');
            await run(site, false, 'token');
            assert.equal(requests.length, 1);
            assert.equal(await run(site, true, 'token'), true);
            assert.equal(requests[1][0], site + '/api/mobile/ios/devices/unregister/');
            assert.deepEqual(JSON.parse(requests[1][1].body), {deviceId: 'installed-device'});
        })().catch(error => { console.error(error); process.exitCode = 1; });
        """
        subprocess.run(["node", "-e", probe], input=script, text=True, check=True)
