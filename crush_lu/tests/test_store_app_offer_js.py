"""Execute store-app.js and its Alpine component against browser stubs.

The source's unrelated shared-helper import is removed in the Node probe.
None of the store/component methods under test use those helpers.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
JS_ROOT = Path(__file__).resolve().parents[1] / "static/crush_lu/js"

PROBE = r"""
const fs = require("fs");
const vm = require("vm");
const [jsRoot, optionsJson] = process.argv.slice(1);
const options = JSON.parse(optionsJson);
const NOW = 1800000000000;
const values = new Map(Object.entries({
    "crush-pwa-sessions": "2", "crush-pwa-last-seen": String(NOW),
    ...(options.values || {}),
}));

function visit() {
    const components = {}, stores = {}, listeners = {};
    const blocked = key => options.writeBlocked && key === "crush-store-app-dismissed";
    const sandbox = {
        console, URL, URLSearchParams,
        Date: class extends Date { static now() { return NOW; } },
        CustomEvent: class {
            constructor(type, details = {}) {
                this.type = type; this.detail = details.detail;
            }
        },
        setTimeout: () => 0, clearTimeout: () => {},
        localStorage: {
            getItem(key) {
                if (options.readBlocked) throw new Error("storage blocked");
                return values.has(key) ? values.get(key) : null;
            },
            setItem(key, value) {
                if (blocked(key)) throw new Error("storage blocked");
                values.set(key, String(value));
            },
            removeItem(key) { values.delete(key); },
        },
        location: { pathname: options.path || "/en/dashboard/", search: "" },
        navigator: { userAgent: options.userAgent || "Chrome", standalone: false },
        matchMedia: () => ({ matches: !!options.webApp }),
        addEventListener(name, callback) {
            (listeners[name] ||= []).push(callback);
        },
        dispatchEvent(event) {
            (listeners[event.type] || []).forEach(callback => callback(event));
        },
        document: {
            readyState: "complete",
            documentElement: { hasAttribute: () => !!options.native },
            body: { classList: { contains: () => false } },
            addEventListener(name, callback) {
                (listeners[name] ||= []).push(callback);
            },
            getElementById: id => id !== "store-app-banner" || options.noBanner
                ? null
                : {
                    dataset: { platform: options.ios ? "ios" : "android" },
                    hasAttribute: () => !!options.hasStoreApp,
                },
        },
        Alpine: {
            data(name, factory) { components[name] = factory; },
            store(name, value) {
                if (value) { stores[name] = value; if (value.init) value.init(); }
                return stores[name];
            },
        },
    };
    if (!options.firefox) sandbox.onbeforeinstallprompt = null;
    sandbox.window = sandbox;
    vm.createContext(sandbox);
    const source = fs.readFileSync(jsRoot + "/alpine/core.js", "utf8");
    vm.runInContext(source.replace(/^import .*;$/m, ""), sandbox);
    sandbox.dispatchEvent({type: "alpine:init"});
    const banner = components.storeAppBanner();
    banner.init();
    vm.runInContext(fs.readFileSync(jsRoot + "/store-app.js", "utf8"), sandbox);
    let prevented = false;
    if (options.chromeOffer) {
        sandbox.dispatchEvent({
            type: "beforeinstallprompt", preventDefault() { prevented = true; },
        });
    }
    return { banner, prompts: stores.prompts, prevented };
}

let v = visit();
const before = v.banner.visible, place = v.banner.place, prevented = v.prevented;
if (options.dismiss) v.banner.dismiss();
const after = v.banner.visible, activeAfter = v.prompts.active;
const timestamp = values.get("crush-store-app-dismissed") || null;
v = visit();
process.stdout.write(JSON.stringify({
    before, place, prevented, after, activeAfter, timestamp,
    afterReload: v.banner.visible, sessions: values.get("crush-pwa-sessions"),
}));
"""


def probe(**options):
    result = subprocess.run(
        [NODE, "-e", PROBE, str(JS_ROOT), json.dumps(options)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(NODE is None, reason="node is not installed")
class TestStoreAppOffer:
    def test_chrome_waits_for_its_own_offer_and_replaces_it(self):
        # Chrome stays silent where the app is installed already.
        assert probe()["before"] is False
        result = probe(chromeOffer=True)
        assert result["prevented"] is True
        assert (result["before"], result["place"]) == (True, "browser")

    @pytest.mark.parametrize(
        "browser", [{"firefox": True}, {"userAgent": "SamsungBrowser/28.0 Chrome"}]
    )
    def test_browsers_without_a_store_offer_get_ours_at_once(self, browser):
        result = probe(**browser)
        assert (result["before"], result["place"]) == (True, "browser")

    @pytest.mark.parametrize("ios", [False, True])
    def test_installed_web_app_points_to_the_store_app(self, ios):
        result = probe(webApp=True, ios=ios)
        assert (result["before"], result["place"]) == (True, "web-app")

    def test_safari_makes_its_own_offer(self):
        assert probe(ios=True)["before"] is False

    @pytest.mark.parametrize("browser", [{"firefox": True}, {"chromeOffer": True}])
    def test_member_with_the_app_gets_no_offer_in_the_browser(self, browser):
        assert probe(hasStoreApp=True, **browser)["before"] is False

    def test_member_with_the_app_may_remove_the_web_app(self):
        assert probe(hasStoreApp=True, webApp=True)["place"] == "web-app"

    def test_no_offer_inside_the_apps(self):
        result = probe(native=True, webApp=True)
        assert result["before"] is False

    @pytest.mark.parametrize(
        "path", ["/en/account/settings/", "/fr/id/data/gdpr/", "/en/payments/1/"]
    )
    def test_no_offer_on_account_and_payment_pages(self, path):
        assert probe(path=path, webApp=True)["before"] is False
        # Chrome's offer stays away as well.
        assert probe(path=path, chromeOffer=True)["prevented"] is True

    def test_visits_count_without_an_offer(self):
        """The push prompt waits for the second visit too, also on an iPhone."""
        result = probe(noBanner=True, values={"crush-pwa-last-seen": "1"})
        assert result["before"] is False
        assert result["sessions"] == "3"

    def test_first_visit_gets_no_offer(self):
        assert probe(webApp=True, values={"crush-pwa-sessions": "1"})["before"] is False

    @pytest.mark.parametrize("where", [{"webApp": True}, {"chromeOffer": True}])
    def test_dismissed_offer_stays_away_after_reload(self, where):
        result = probe(dismiss=True, **where)
        assert result["before"] is True
        assert result["after"] is False
        assert result["activeAfter"] is None
        assert result["timestamp"] == "1800000000000"
        assert result["afterReload"] is False

    @pytest.mark.parametrize(
        "value", ["true", "bad", "1797408000000", "1800000000001", "-1", "42junk"]
    )
    def test_expired_or_invalid_timestamp_allows_offer(self, value):
        result = probe(webApp=True, values={"crush-store-app-dismissed": value})
        assert result["before"] is True
        assert result["timestamp"] is None

    def test_unexpired_timestamp_suppresses_offer(self):
        values = {"crush-store-app-dismissed": "1797408000001"}
        assert probe(webApp=True, values=values)["before"] is False

    def test_dismissing_the_old_web_app_card_does_not_count(self):
        values = {"crush-pwa-install-dismissed": "1799999999000"}
        assert probe(webApp=True, values=values)["before"] is True

    def test_storage_read_failure_makes_no_offer(self):
        assert probe(readBlocked=True, webApp=True)["before"] is False

    def test_failed_timestamp_write_still_hides_current_offer(self):
        result = probe(writeBlocked=True, webApp=True, dismiss=True)
        assert result["before"] is True
        assert result["after"] is False
        assert result["activeAfter"] is None
