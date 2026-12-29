/**
 * Crush.lu: offer the app from the phone's store.
 *
 * Counts the visits that Alpine.store("prompts") waits for, and decides
 * whether partials/store_app_banner.html is offered and with which text. The
 * web app itself is no longer offered; one that is already installed keeps
 * working and tells its member about the store app.
 */
(function () {
    "use strict";

    // Never on account pages (incl. the account drill-down,
    // /profile/edit/?section=account), checkout or the Connect wizard.
    function isSuppressed() {
        if (document.body.classList.contains("connect-wizard")) return true;
        var path = location.pathname;
        if (
            /^\/([a-z]{2}\/)?(profile\/edit|id\/profile)\/$/.test(path) &&
            new URLSearchParams(location.search).get("section") === "account"
        ) {
            return true;
        }
        return /^\/([a-z]{2}\/)?(account|id\/account|id\/data|payments)\//.test(path);
    }

    // A page view within 30 min of the last one (a reload, an email link, an
    // event in a new tab) belongs to the same visit; one after a longer gap
    // starts a new session, even in a tab the browser kept or restored.
    function sessionCount() {
        try {
            var count = parseInt(localStorage.getItem("crush-pwa-sessions"), 10) || 0;
            var now = Date.now();
            var last = parseInt(localStorage.getItem("crush-pwa-last-seen"), 10) || 0;
            if (!count || now - last > 30 * 60 * 1000) {
                count += 1;
                localStorage.setItem("crush-pwa-sessions", String(count));
            }
            localStorage.setItem("crush-pwa-last-seen", String(now));
            return count;
        } catch (e) {
            return 0; // storage blocked: never nag
        }
    }

    function isWebApp() {
        return (
            window.matchMedia("(display-mode: standalone)").matches ||
            window.navigator.standalone === true
        );
    }

    if (document.documentElement.hasAttribute("data-native-app")) return;
    var sessions = sessionCount();
    var banner = document.getElementById("store-app-banner");
    if (!banner) return;

    function offer(place) {
        if (isSuppressed() || sessions < 2) return;
        window.dispatchEvent(
            new CustomEvent("store-app-offer", { detail: { place: place } }),
        );
    }

    if (isWebApp()) {
        offer("web-app");
        return;
    }

    // Safari makes its own offer (the apple-itunes-app tag in base.html) and
    // knows whether the app is installed, which a page can't find out.
    if (banner.dataset.platform === "ios") return;

    // Chrome fires this only where its own offer of the Play Store app (see
    // related_applications in the manifest) would show. Ours replaces it.
    window.addEventListener("beforeinstallprompt", function (e) {
        e.preventDefault();
        if (!banner.hasAttribute("data-has-store-app")) offer("browser");
    });

    // Firefox has no such event, and Samsung's browser makes no store offer.
    var waitsForChrome =
        "onbeforeinstallprompt" in window &&
        !/SamsungBrowser/.test(navigator.userAgent);
    if (!waitsForChrome && !banner.hasAttribute("data-has-store-app")) {
        offer("browser");
    }
})();
