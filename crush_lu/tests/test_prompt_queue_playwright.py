"""Playwright: the prompt queue on a phone (UX review Wave 2 · WP8).

``test_prompt_queue.py`` pins the markup. Only a browser can prove the
runtime rules in ``Alpine.store("prompts")``, ``store-app.js`` and the push
settings cards:

* 8-01 — one prompt at a time (cookie > messages > install > push); the cookie
  sheet and the push prompt sit on top of the tab bar instead of covering it;
  the store app offer only comes from the 2nd session, never on /account/,
  and is an overlay that shifts no content.
* 8-09 — "Checking notification support…" gives up after 3 s with Try Again.

The default user agent is Samsung's browser, where store-app.js makes its offer
without waiting for ``beforeinstallprompt``. The French push settings tests also
cover Android Chrome and the Play app.

Excluded from the default run (``-m "not playwright"`` in pytest.ini). Run:
    pytest -m playwright crush_lu/tests/test_prompt_queue_playwright.py -n 0
"""

import json
import re

import pytest

pytest.importorskip("playwright")

from django.conf import settings  # noqa: E402
from django.test import Client  # noqa: E402
from playwright.sync_api import expect  # noqa: E402

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]

PHONE = {"width": 390, "height": 844}
# The push cards live in the account drill-down's notifications sub-section
# since /account/settings/ was retired (UX Wave 4 · WP9b).
NOTIFICATIONS = "/en/profile/edit/?section=account&sub=notifications"
SAMSUNG_UA = (
    "Mozilla/5.0 (Linux; Android 14; SM-S921B) AppleWebKit/537.36 "
    "(KHTML, like Gecko) SamsungBrowser/28.0 Chrome/130.0.0.0 Mobile Safari/537.36"
)
IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
APP_STORE_URL = "https://apps.apple.com/app/id1234567890"
DECLINED = json.dumps({"essential": True, "analytics": False, "marketing": False})
OPTIONAL_EXTERNAL_RESOURCES = (
    "**://fonts.googleapis.com/**",
    "**://fonts.gstatic.com/**",
)

# A returning visitor: one earlier session already counted.
RETURNING_VISITOR_JS = """
if (!sessionStorage.getItem("pq-seeded")) {
    sessionStorage.setItem("pq-seeded", "1");
    localStorage.setItem("crush-pwa-sessions", "1");
}
"""
# Record where the content started, to prove the store app offer shifts nothing.
MAIN_TOP_JS = """
document.addEventListener("DOMContentLoaded", () => {
    const main = document.getElementById("main-content");
    window.__mainTop = main ? main.getBoundingClientRect().top : null;
});
"""
# The web app a member once put on their home screen.
WEB_APP_JS = """
const realMatchMedia = window.matchMedia.bind(window);
window.matchMedia = query => query === "(display-mode: standalone)"
    ? Object.assign(new EventTarget(), {matches: true, media: query})
    : realMatchMedia(query);
"""
# No service worker ever answers (failed registration, private mode, WebView).
HANGING_SW_JS = """
Object.defineProperty(ServiceWorkerContainer.prototype, "ready", {
    configurable: true,
    get() { return new Promise(() => {}); },
});
"""


def _member():
    """An approved member with a first confirmed booking: since UX Wave 4 ·
    WP13a (decision I) only such a member gets the store app offer and the
    push prompt."""
    from crush_lu.tests.test_prompt_queue import _make_eligible_member

    return _make_eligible_member("prompt-queue@example.com")


def _phone(
    browser,
    live_server,
    user,
    *,
    consent=True,
    returning=False,
    extra=None,
    user_agent=SAMSUNG_UA,
):
    context = browser.new_context(
        viewport=PHONE,
        user_agent=user_agent,
        extra_http_headers=extra or {},
        has_touch="Android" in user_agent,
    )
    for pattern in OPTIONAL_EXTERNAL_RESOURCES:
        context.route(
            pattern,
            lambda route: route.fulfill(status=200, content_type="text/css", body=""),
        )
    client = Client()
    client.force_login(user)
    cookies = [
        {
            "name": settings.SESSION_COOKIE_NAME,
            "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": live_server.url,
        }
    ]
    if consent:
        cookies.append(
            {"name": "cookie_consent", "value": DECLINED, "url": live_server.url}
        )
    context.add_cookies(cookies)
    context.add_init_script(MAIN_TOP_JS)
    if returning:
        context.add_init_script(RETURNING_VISITOR_JS)
    return context.new_page()


def _open(page, url):
    response = page.goto(url)
    assert response is not None and response.ok, response and response.status
    page.wait_for_function("() => window.Alpine && Alpine.store('prompts')")


def _nav_top(page):
    return page.locator("nav.bottom-nav").bounding_box()["y"]


def _settle(page):
    """Let the x-transition enter animations finish before measuring."""
    page.wait_for_function("() => document.getAnimations().length === 0")


def _bottom(locator):
    _settle(locator.page)
    box = locator.bounding_box()
    return box["y"] + box["height"]


def test_first_visit_cookie_sheet_sits_above_the_tab_bar_and_no_offer(
    browser, live_server
):
    page = _phone(browser, live_server, _member(), consent=False)
    _open(page, f"{live_server.url}/en/events/")

    sheet = page.locator("#cookie-consent-banner")
    expect(sheet).to_be_visible()
    assert abs(_bottom(sheet) - _nav_top(page)) <= 1
    assert page.evaluate("() => Alpine.store('prompts').active") == "cookie"
    # First session: the store app is not offered at all.
    page.wait_for_timeout(500)
    expect(page.locator("#store-app-banner")).to_be_hidden()
    assert page.evaluate("() => localStorage.getItem('crush-pwa-sessions')") == "1"


def test_second_session_offer_waits_for_the_cookie_choice(browser, live_server):
    page = _phone(browser, live_server, _member(), consent=False, returning=True)
    _open(page, f"{live_server.url}/en/events/")

    card = page.locator("#store-app-banner")
    expect(page.locator("#cookie-consent-banner")).to_be_visible()
    page.wait_for_timeout(500)
    expect(card).to_be_hidden()

    page.locator("#cookie-btn-decline").click()
    expect(card).to_be_visible()
    expect(card.get_by_role("link", name="Get the app")).to_have_attribute(
        "href", "https://play.google.com/store/apps/details?id=lu.crush.app"
    )
    expect(card.get_by_text("remove this old version")).to_be_hidden()


def test_second_session_offer_is_an_overlay_above_the_tab_bar(browser, live_server):
    page = _phone(browser, live_server, _member(), returning=True)
    _open(page, f"{live_server.url}/en/events/")

    card = page.locator("#store-app-banner")
    expect(card).to_be_visible()
    assert card.evaluate("el => getComputedStyle(el).position") == "fixed"
    # 8px (mb-2) above the tab bar.
    assert abs(_nav_top(page) - _bottom(card) - 8) <= 1
    main_top = page.evaluate(
        "() => document.getElementById('main-content').getBoundingClientRect().top"
    )
    assert main_top == page.evaluate("() => window.__mainTop")
    dismiss = page.locator("#store-app-dismiss").bounding_box()
    assert dismiss["width"] >= 44 and dismiss["height"] >= 44


def test_flash_message_holds_the_offer_until_dismissed(browser, live_server):
    from django.contrib.messages import constants
    from django.contrib.messages.storage.base import Message
    from django.contrib.messages.storage.cookie import CookieStorage
    from django.http import HttpRequest

    page = _phone(browser, live_server, _member(), returning=True)
    storage = CookieStorage(HttpRequest())
    encoded = storage._encode([Message(constants.ERROR, "Something went wrong")])
    page.context.add_cookies(
        [{"name": storage.cookie_name, "value": encoded, "url": live_server.url}]
    )
    _open(page, f"{live_server.url}/en/events/")

    message = page.get_by_role("alert").filter(has_text="Something went wrong")
    expect(message).to_be_visible()
    page.wait_for_timeout(500)
    expect(page.locator("#store-app-banner")).to_be_hidden()

    message.get_by_role("button", name="Dismiss this message").click()
    expect(page.locator("#store-app-banner")).to_be_visible()


@pytest.mark.parametrize(
    "path",
    [
        "/en/account/settings/",  # retired URL: 301 to the drill-down overview
        "/en/profile/edit/?section=account&sub=settings",
        NOTIFICATIONS,
        "/fr/id/account/?sub=notifications",
        "/fr/id/profile/?section=account&sub=notifications",
        "/en/account/delete/",
    ],
)
def test_no_offer_on_account_pages(browser, live_server, path):
    page = _phone(browser, live_server, _member(), returning=True)
    _open(page, f"{live_server.url}{path}")
    page.wait_for_timeout(500)
    expect(page.locator("#store-app-banner")).to_be_hidden()
    assert page.evaluate("() => Alpine.store('prompts').install") is False


def test_profile_edit_outside_the_account_section_keeps_the_offer(browser, live_server):
    page = _phone(browser, live_server, _member(), returning=True)
    _open(page, f"{live_server.url}/en/profile/edit/")
    expect(page.locator("#store-app-banner")).to_be_visible()


def test_installed_web_app_points_to_the_store_app(browser, live_server):
    from crush_lu.models import AndroidAppDevice

    user = _member()
    page = _phone(browser, live_server, user, returning=True)
    page.context.add_init_script(WEB_APP_JS)
    _open(page, f"{live_server.url}/en/events/")
    card = page.locator("#store-app-banner")
    expect(card.get_by_text("Crush.lu is now on Google Play")).to_be_visible()
    expect(card.get_by_text("Then remove this old version")).to_be_visible()
    expect(card.get_by_text("Free on Google Play")).to_be_hidden()
    expect(card.get_by_role("link", name="Get the app")).to_be_visible()

    # Once the app is there, only the old icon is left to remove.
    AndroidAppDevice.objects.create(user=user, registration_token="has-the-app")
    _open(page, f"{live_server.url}/en/events/")
    expect(card.get_by_text("You already have the Crush.lu app")).to_be_visible()
    expect(card.get_by_role("link")).to_have_count(0)

    # Dismissed: quiet on the following pages.
    page.locator("#store-app-dismiss").click()
    expect(card).to_be_hidden()
    _open(page, f"{live_server.url}/en/dashboard/")
    page.wait_for_timeout(500)
    expect(card).to_be_hidden()


def test_iphone_web_app_points_to_the_app_store_once_it_is_there(
    browser, live_server, settings
):
    user = _member()
    page = _phone(browser, live_server, user, returning=True, user_agent=IPHONE_UA)
    page.context.add_init_script(WEB_APP_JS)
    settings.IOS_APP_STORE_URL = ""
    _open(page, f"{live_server.url}/en/events/")
    expect(page.locator("#store-app-banner")).to_have_count(0)

    settings.IOS_APP_STORE_URL = APP_STORE_URL
    _open(page, f"{live_server.url}/en/events/")
    card = page.locator("#store-app-banner")
    expect(card.get_by_text("Crush.lu is now in the App Store")).to_be_visible()
    expect(card.get_by_role("link", name="Get the app")).to_have_attribute(
        "href", APP_STORE_URL
    )


@pytest.mark.parametrize("user_agent", [IPHONE_UA, "Mozilla/5.0 (Windows NT 10.0)"])
def test_push_prompt_needs_no_store_app_offer(browser, live_server, user_agent):
    """store-app.js counts the visits that the web app's push prompt waits for,
    so it has to load where there is no store app to offer too."""
    page = _phone(browser, live_server, _member(), user_agent=user_agent)
    page.context.add_init_script(
        RETURNING_VISITOR_JS + WEB_APP_JS + PERMISSION_DEFAULT_JS + PUSH_READY_JS
    )
    _open(page, f"{live_server.url}/en/events/")
    expect(page.locator("#store-app-banner")).to_have_count(0)
    expect(page.locator("[x-data='pushActivationPrompt']")).to_be_visible(timeout=15000)
    assert page.evaluate("() => localStorage.getItem('crush-pwa-sessions')") == "2"


def test_push_prompt_waits_behind_the_offer_and_clears_the_tab_bar(
    browser, live_server
):
    page = _phone(browser, live_server, _member(), returning=True)
    _open(page, f"{live_server.url}/en/events/")
    expect(page.locator("#store-app-banner")).to_be_visible()

    prompt = page.locator("[x-data='pushActivationPrompt']")
    prompt.evaluate("el => { Alpine.$data(el).shouldShowPrompt = true; }")
    page.wait_for_timeout(400)
    expect(prompt).to_be_hidden()

    page.locator("#store-app-dismiss").click()
    expect(prompt).to_be_visible()
    assert abs(_bottom(prompt) - _nav_top(page)) <= 1


def test_push_settings_check_times_out_with_try_again(browser, live_server):
    page = _phone(browser, live_server, _member())
    page.context.add_init_script(HANGING_SW_JS)
    # Headless Chromium reports "denied" by default; this visitor has not
    # blocked anything, so only Retry can help.
    page.context.add_init_script(PERMISSION_DEFAULT_JS)
    _open(page, f"{live_server.url}{NOTIFICATIONS}")

    card = page.locator("[x-data='pushPreferences']")
    checking = card.get_by_text("Checking notification support...")
    timed_out = card.get_by_text(
        "We couldn't check notification support on this device."
    )
    expect(timed_out).to_be_visible(timeout=6000)
    expect(checking).to_be_hidden()

    card.get_by_role("button", name="Try Again").click()
    expect(checking).to_be_visible()
    expect(timed_out).to_be_visible(timeout=6000)


# The same visit in a new tab: sessionStorage is fresh, the last page view
# was a minute ago.
SAME_VISIT_NEW_TAB_JS = """
if (!sessionStorage.getItem("pq-seeded")) {
    sessionStorage.setItem("pq-seeded", "1");
    localStorage.setItem("crush-pwa-sessions", "1");
    localStorage.setItem("crush-pwa-last-seen", String(Date.now() - 60 * 1000));
}
"""
# Notifications neither granted nor blocked yet.
PERMISSION_DEFAULT_JS = """
Object.defineProperty(Notification, "permission", {
    configurable: true,
    get() { return "default"; },
});
"""
# Push works here, and this browser has no subscription yet.
PUSH_READY_JS = """
Object.defineProperty(ServiceWorkerContainer.prototype, "ready", {
    configurable: true,
    get: () => Promise.resolve({
        pushManager: {getSubscription: async () => null},
    }),
});
"""
# A browser with a service worker but no Push API (e.g. an iOS Safari tab).
NO_PUSH_MANAGER_JS = "delete window.PushManager;"


def test_new_tab_in_the_same_visit_is_not_a_second_session(browser, live_server):
    page = _phone(browser, live_server, _member())
    page.context.add_init_script(SAME_VISIT_NEW_TAB_JS)
    _open(page, f"{live_server.url}/en/events/")

    page.wait_for_timeout(500)
    expect(page.locator("#store-app-banner")).to_be_hidden()
    assert page.evaluate("() => localStorage.getItem('crush-pwa-sessions')") == "1"


def test_coach_card_without_push_api_says_not_supported_not_retry(browser, live_server):
    from crush_lu.models import CrushCoach

    user = _member()
    CrushCoach.objects.create(user=user, bio="Coach", is_active=True)
    page = _phone(browser, live_server, user)
    page.context.add_init_script(HANGING_SW_JS)
    page.context.add_init_script(NO_PUSH_MANAGER_JS)
    _open(page, f"{live_server.url}{NOTIFICATIONS}")

    card = page.locator("[x-data='coachPushPreferences']")
    expect(card).to_be_visible()
    page.wait_for_timeout(3500)
    expect(
        card.get_by_text("We couldn't check notification support on this device.")
    ).to_be_hidden()
    expect(card.get_by_text("Try Again")).to_be_hidden()
    expect(card.get_by_text("Push notifications not available")).to_be_visible()


# A tab the browser kept (or restored) from a visit two hours ago.
RESTORED_TAB_JS = """
if (!sessionStorage.getItem("pq-seeded")) {
    sessionStorage.setItem("pq-seeded", "1");
    sessionStorage.setItem("crush-pwa-session", "1");
    localStorage.setItem("crush-pwa-sessions", "1");
    localStorage.setItem(
        "crush-pwa-last-seen", String(Date.now() - 2 * 60 * 60 * 1000)
    );
}
"""
# The visitor blocked notifications for the site in browser settings.
PERMISSION_DENIED_JS = """
Object.defineProperty(Notification, "permission", {
    configurable: true,
    get() { return "denied"; },
});
"""


def test_restored_tab_after_inactivity_is_a_new_session(browser, live_server):
    page = _phone(browser, live_server, _member())
    page.context.add_init_script(RESTORED_TAB_JS)
    _open(page, f"{live_server.url}/en/events/")

    expect(page.locator("#store-app-banner")).to_be_visible()
    assert page.evaluate("() => localStorage.getItem('crush-pwa-sessions')") == "2"


def test_blocked_notifications_win_over_try_again(browser, live_server):
    page = _phone(browser, live_server, _member())
    page.context.add_init_script(HANGING_SW_JS)
    page.context.add_init_script(PERMISSION_DENIED_JS)
    _open(page, f"{live_server.url}{NOTIFICATIONS}")

    card = page.locator("[x-data='pushPreferences']")
    expect(card.get_by_text("Notifications blocked")).to_be_visible(timeout=6000)
    page.wait_for_timeout(3500)
    expect(card.get_by_text("Notifications blocked")).to_be_visible()
    expect(card.get_by_role("button", name="Try Again")).to_have_count(0)


def test_whatsapp_button_tucks_away_while_the_offer_shows(browser, live_server):
    from crush_lu import context_processors
    from crush_lu.models import CrushSiteConfig

    config = CrushSiteConfig.get_config()
    config.whatsapp_enabled = True
    config.whatsapp_number = "352000000"
    config.save()
    context_processors._site_config_cache["config"] = None
    try:
        page = _phone(browser, live_server, _member(), returning=True)
        _open(page, f"{live_server.url}/en/events/")

        fab = page.locator(".crush-whatsapp-btn")
        expect(page.locator("#store-app-banner")).to_be_visible()
        expect(fab).to_have_class(re.compile(r"crush-whatsapp-btn--tucked"))

        page.locator("#store-app-dismiss").click()
        expect(page.locator("#store-app-banner")).to_be_hidden()
        expect(fab).not_to_have_class(re.compile(r"crush-whatsapp-btn--tucked"))
    finally:
        context_processors._site_config_cache["config"] = None


def test_push_card_offers_retry_when_the_push_script_never_loads(browser, live_server):
    page = _phone(browser, live_server, _member())
    page.context.add_init_script(PERMISSION_DEFAULT_JS)
    page.route("**/push-notifications.js*", lambda route: route.abort())
    _open(page, f"{live_server.url}{NOTIFICATIONS}")

    card = page.locator("[x-data='pushPreferences']")
    expect(
        card.get_by_text("We couldn't check notification support on this device.")
    ).to_be_visible(timeout=6000)
    expect(card.get_by_role("button", name="Enable Push Notifications")).to_have_count(
        0
    )


# Exercise the real settings UI and Django endpoints without involving the
# browser vendor's push service or prompting for real notification permission.
ANDROID_PUSH_JS = """
let permission = sessionStorage.pushEnabled ? 'granted' : 'default';
Object.defineProperty(Notification, 'permission', {get: () => permission});
window.permissionAnswer = 'granted';
window.requests = 0;
Notification.requestPermission = async () => {
    window.requests++;
    permission = window.permissionAnswer;
    return permission;
};
const subscription = {
    endpoint: 'https://fcm.googleapis.com/fcm/send/test-android',
    getKey: () => new Uint8Array([1, 2, 3]).buffer,
};
const pushManager = {
    getSubscription: async () => sessionStorage.pushEnabled ? subscription : null,
    subscribe: async () => {
        sessionStorage.pushEnabled = 'yes';
        return subscription;
    },
};
Object.defineProperty(ServiceWorkerContainer.prototype, 'ready', {
    get: () => Promise.resolve({pushManager}),
});
"""


def _android_push(browser, live_server, user):
    page = _phone(
        browser,
        live_server,
        user,
        user_agent="Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
        "Chrome/120.0 Mobile Safari/537.36",
    )
    page.add_init_script(ANDROID_PUSH_JS)
    _open(page, f"{live_server.url}/fr/id/account/?sub=notifications")
    card = page.locator("#push-notifications")
    button = card.get_by_role("button", name="Activer les notifications push")
    expect(button).to_be_visible()
    return page, card, button


def test_french_android_push_permission_blocked(browser, live_server):
    page, card, button = _android_push(browser, live_server, _member())
    page.evaluate("window.permissionAnswer = 'denied'")
    button.tap()
    assert page.evaluate("window.requests") == 1
    expect(card.get_by_text("Notifications bloquées", exact=True)).to_be_visible()
    expect(card.get_by_text("Autorisations", exact=False)).to_be_visible()
    expect(button).to_be_hidden()


def test_french_android_prompt_does_not_claim_success_after_denial(
    browser, live_server
):
    page = _phone(
        browser, live_server, _member(), returning=True, user_agent="Android Chrome/120"
    )
    page.add_init_script(ANDROID_PUSH_JS)
    _open(page, f"{live_server.url}/fr/events/")
    page.evaluate("window.permissionAnswer = 'denied'")
    prompt = page.locator("[x-data='pushActivationPrompt']")
    prompt.evaluate("el => { Alpine.$data(el).shouldShowPrompt = true; }")
    prompt.get_by_role("button", name="Activer maintenant").tap()
    expect(page.locator("#toast-container")).to_contain_text("Permission refusée")
    assert not prompt.evaluate("el => Alpine.$data(el).hasPushEnabled")
    assert not page.evaluate("window.CrushPushNotifications.refresh()")


def test_french_android_push_enable_and_edit(browser, live_server, settings):
    from crush_lu.models import PushSubscription

    settings.VAPID_PUBLIC_KEY = "A" * 87
    user = _member()
    page, card, button = _android_push(browser, live_server, user)
    page.evaluate("window.permissionAnswer = 'default'")
    button.tap()
    expect(card.get_by_role("alert")).to_contain_text("Réessayez")
    expect(button).to_be_enabled()
    page.evaluate("window.permissionAnswer = 'granted'")
    with page.expect_response("**/api/push/subscribe/") as response:
        button.tap()
    assert response.value.ok
    expect(card.get_by_text("Cet appareil", exact=True)).to_be_visible()
    expect(button).to_be_hidden()
    expect(card.get_by_role("switch")).to_have_count(4)
    with page.expect_response("**/api/push/preferences/") as saved:
        card.get_by_text("Nouveaux messages", exact=True).tap()
    assert saved.value.ok
    assert not PushSubscription.objects.get(user=user).notify_new_messages


def test_french_android_play_settings(browser, live_server):
    from crush_lu.models import AndroidAppDevice

    user = _member()
    device = AndroidAppDevice.objects.create(
        user=user,
        registration_token="local-test-token",
        device_name="Pixel 8",
        notify_profile_updates=False,
    )
    page = _phone(browser, live_server, user, user_agent="Android CrushLUAndroid/1.0.4")
    _open(page, f"{live_server.url}/fr/id/account/?sub=notifications")
    card = page.locator("#push-notifications-native")
    expect(card).to_contain_text("Notifications de l’application Android")
    expect(card).to_contain_text("Pixel 8")
    expect(card.get_by_role("switch")).to_have_count(4)
    expect(card.locator('[data-pref-key="profileUpdates"]')).not_to_be_checked()
    expect(card.locator('[data-pref-key="newMessages"]')).to_be_enabled()
    expect(page.locator(".enable-push-btn")).to_have_count(0)
    url = f"**/api/mobile/android/devices/{device.pk}/preferences/"
    messages = card.get_by_text("Nouveaux messages", exact=True)
    with page.expect_response(url) as saved:
        messages.tap()
    assert saved.value.ok
    device.refresh_from_db()
    assert not device.notify_new_messages
    page.reload()
    switch = card.locator('[data-pref-key="newMessages"]')
    expect(switch).not_to_be_checked()
    page.route(url, lambda route: route.fulfill(status=403))
    with page.expect_response(url):
        messages.tap()
    expect(switch).to_be_enabled()
    expect(switch).not_to_be_checked()

    # Older Play builds consume the intent without opening a settings activity.
    link = card.locator("[data-os-settings-link]")
    link.evaluate("el => el.addEventListener('click', e => e.preventDefault())")
    link.tap()
    expect(card.get_by_text("Paramètres → Applications → Crush.lu")).to_be_visible()
