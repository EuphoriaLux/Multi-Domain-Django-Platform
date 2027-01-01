"""OTP modal on the actual onboarding page, using the shipped CSP bundle."""

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

from crush_lu.tests.test_phone_otp_dialog_playwright import (
    PHONE,
    _fill_code,
)  # noqa: E402

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.axe_smoke,
    pytest.mark.django_db(transaction=True),
]


def test_real_onboarding_success_focuses_continue_when_opener_disappears(
    browser, live_server, settings
):
    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from crush_lu.models import CrushProfile
    from crush_lu.tests.test_onboarding_journey_e2e import _grant_consent
    from crush_lu.tests.test_prompt_queue_playwright import _open, _phone

    settings.DEBUG = False  # The page must load core.min.js, as production does.
    user = get_user_model().objects.create_user(
        username="otp-dialog@example.com",
        email="otp-dialog@example.com",
        password="test-password",
    )
    _grant_consent(user)
    CrushProfile.objects.create(
        user=user, phone_number=PHONE, welcome_seen_at=timezone.now()
    )
    page = _phone(browser, live_server, user)
    try:
        for pattern in (
            "**://www.gstatic.com/firebasejs/**",
            "**://cdn.jsdelivr.net/npm/intl-tel-input@*/**",
        ):
            page.route(
                pattern,
                lambda route: route.fulfill(content_type="text/javascript", body=""),
            )
        page.route(
            "**/static/crush_lu/js/phone-verification.js",
            lambda route: route.fulfill(
                content_type="text/javascript",
                body="""
                    window.PhoneVerification = class {
                        constructor(options) {
                            this.options = options;
                            this.csrfToken = options.csrfToken;
                        }
                        sendVerificationCode(phone) {
                            return Promise.resolve({success: true});
                        }
                        verifyCode() {
                            return Promise.resolve({
                                success: true, phone_number: '+352621123456',
                            });
                        }
                    };
                """,
            ),
        )
        page.route(
            "**/api/phone/check-available/",
            lambda route: route.fulfill(
                content_type="application/json", body='{"available": true}'
            ),
        )
        page.add_init_script("""
            window.phoneEvents = [];
            window.appInsights = { trackEvent(event) {
                if (event.name === 'onboarding_phone') phoneEvents.push(event.properties);
            }};
        """)
        _open(page, f"{live_server.url}/en/onboarding/phone/")
        assert page.locator('script[src*="/alpine/core.min.js"]').count() == 1
        assert page.locator("[data-phone-scope]").get_attribute("data-phone-scope")
        field = page.locator("#onboarding_phone_input")
        field.fill("+31612345678")
        expect(
            page.get_by_text("Verification is unavailable", exact=False)
        ).to_be_visible()
        expect(page.get_by_role("button", name="Verify", exact=True)).to_be_disabled()
        assert page.evaluate("phoneEvents.at(-1).reason") == "unsupported_region"
        assert "31612345678" not in page.evaluate("JSON.stringify(phoneEvents)")
        field.fill(PHONE)
        opener = page.get_by_role("button", name="Verify", exact=True)
        opener.click()
        dialog = page.get_by_role("dialog", name="Verify Your Phone")
        expect(dialog).to_be_visible()
        expect(page.locator("#otp-0")).to_be_focused()
        _fill_code(page)
        expect(dialog.get_by_role("heading", name="Phone Verified!")).to_be_focused()
        expect(opener).to_be_hidden()
        assert page.evaluate("phoneEvents.map(e => e.stage)") == [
            "viewed",
            "number_entered",
            "blocked",
            "selected",
            "send_requested",
            "send_accepted",
            "code_started",
            "verify_requested",
            "verified",
        ]
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("link", name="Continue", exact=False)).to_be_focused()
    finally:
        page.context.close()


@pytest.fixture
def phone_tab(browser, live_server, settings):
    """Signed-in mobile tab. The browser never reaches a delivery or ID provider."""
    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from crush_lu.models import CrushProfile
    from crush_lu.tests.test_onboarding_journey_e2e import _grant_consent
    from crush_lu.tests.test_prompt_queue_playwright import (
        IPHONE_UA,
        SAMSUNG_UA,
        _phone,
    )

    settings.DEBUG = False
    # live_server uses loopback HTTP. WebKit won't send Django's renewed
    # HTTPS-only session cookie on the second request to this test server.
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.META_WHATSAPP_ACCESS_TOKEN = "test"
    settings.META_PHONE_NUMBER_ID = "test"
    user = get_user_model().objects.create_user(
        username="phone-recovery@example.com", email="phone-recovery@example.com"
    )
    _grant_consent(user)
    profile = CrushProfile.objects.create(
        user=user, phone_number=PHONE, welcome_seen_at=timezone.now()
    )
    agent = IPHONE_UA if browser.browser_type.name == "webkit" else SAMSUNG_UA
    page = _phone(browser, live_server, user, user_agent=agent)
    for pattern in (
        "**://www.gstatic.com/firebasejs/**",
        "**://cdn.jsdelivr.net/npm/intl-tel-input@*/**",
    ):
        page.route(
            pattern,
            lambda route: route.fulfill(content_type="text/javascript", body=""),
        )
    page.route("**/api/phone/**", lambda route: route.abort())
    page.route(
        "**/static/crush_lu/js/phone-verification.js*",
        lambda route: route.fulfill(
            content_type="text/javascript",
            body="window.PhoneVerification = class { constructor() {} };",
        ),
    )
    page.add_init_script("""
        window.phoneEvents = [];
        window.appInsights = {trackEvent({name, properties}) {
            if (name === 'onboarding_phone') phoneEvents.push(properties);
        }};
    """)
    try:
        yield page, f"{live_server.url}/en/onboarding/phone/", profile
    finally:
        page.context.close()


@pytest.mark.parametrize("stale_csrf", [False, True])
def test_prefill_region_and_expired_availability_check(phone_tab, stale_csrf):
    from crush_lu.tests.test_prompt_queue_playwright import _open

    page, url, _ = phone_tab
    _open(page, url)
    field = page.locator("#onboarding_phone_input")
    whatsapp = page.get_by_role("button", name="Get my code on WhatsApp")
    expect(whatsapp).to_be_enabled()
    assert page.evaluate("phoneEvents.map(e => e.stage)") == ["viewed"]
    expect(page.locator("#phone-options")).to_contain_text("SMS · +352")
    field.fill("+351912345678")
    expect(whatsapp).to_be_hidden()
    sms = page.get_by_role("button", name="Get my code by SMS")
    expect(sms).to_be_enabled()
    if stale_csrf:
        # Send an invalid token to the real, local middleware, never to Firebase.
        page.route(
            "**/api/phone/check-available/",
            lambda route: route.continue_(
                headers={**route.request.headers, "x-csrftoken": "invalid"}
            ),
        )
    else:
        page.route(
            "**/api/phone/check-available/",
            lambda route: route.fulfill(
                content_type="text/html", body="<html>Login</html>"
            ),
        )
    sms.click()
    expect(page.get_by_text("Your session has expired.", exact=False)).to_be_visible()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert page.evaluate("phoneEvents.at(-1).reason") == "session_expired"
    assert "351912345678" not in page.evaluate("JSON.stringify(phoneEvents)")


@pytest.mark.parametrize("edit", [False, True])
def test_late_phone_utils_respect_stored_prefix_and_member_edits(phone_tab, edit):
    from crush_lu.tests.test_prompt_queue_playwright import _open

    page, url, profile = phone_tab
    # Older profiles can contain an international number without the plus.
    profile.phone_number = PHONE.lstrip("+")
    profile.save(update_fields=["phone_number"])
    page.route(
        "**/intlTelInput.min.js",
        lambda route: route.fulfill(
            content_type="text/javascript",
            body="""
                window.intlTelInput = field => ({
                    promise: new Promise(resolve => { window.finishUtils = resolve; }),
                    getSelectedCountryData: () => ({dialCode:'352'}),
                    setNumber: value => { field.value = value; },
                    getNumber: () => field.value,
                    isValidNumber: () => true
                });
            """,
        ),
    )
    _open(page, url)
    field = page.locator("#onboarding_phone_input")
    expect(field).to_have_value(PHONE.lstrip("+"))
    if edit:
        field.fill("+33612345678")
    page.evaluate("finishUtils()")
    expect(field).to_have_value("+33612345678" if edit else PHONE)
    if not edit:
        assert page.evaluate("phoneEvents.map(e => e.stage)") == ["viewed"]
    expect(page.get_by_role("button", name="Get my code on WhatsApp")).to_be_enabled()


@pytest.mark.parametrize(
    "result", ["return_verified", "return_linked", "return_unconfirmed"]
)
def test_luxid_return_uses_server_state_and_consumes_marker_once(phone_tab, result):
    from allauth.socialaccount.models import SocialAccount

    from crush_lu.tests.test_prompt_queue_playwright import _open

    page, url, profile = phone_tab
    _open(page, url)
    # Intercept the request locally. A click alone must never verify anyone.
    page.route(
        "**/accounts/luxid/login/**",
        lambda route: route.fulfill(content_type="text/html", body="Synthetic handoff"),
    )
    with page.expect_request("**/accounts/luxid/login/**") as request:
        page.get_by_role("button", name="Verify with LuxID").click()
    assert request.value.method == "POST"
    assert "process=connect" in request.value.url
    page.wait_for_url("**/accounts/luxid/login/**")
    confirmed = result == "return_verified"
    if result != "return_unconfirmed":
        # Simulate the database result of a trusted callback in the other tab.
        SocialAccount.objects.bulk_create(
            [SocialAccount(user_id=profile.user_id, provider="luxid", uid="linked")]
        )
    if confirmed:
        profile.phone_verified = True
        profile.save(update_fields=["phone_verified"])
    _open(page, url)
    expect(page.locator("[data-phone-scope]")).to_be_visible()
    page.wait_for_function("() => phoneEvents.length > 0", timeout=4000)
    assert page.evaluate("phoneEvents.filter(e => e.stage.startsWith('return_'))") == [
        {"stage": result, "channel": "luxid", "reason": "", "site": "localhost"}
    ]
    if result == "return_linked":
        expect(
            page.get_by_text("Your LuxID is connected.", exact=False)
        ).to_be_visible()
        expect(
            page.get_by_role("button", name="Get my code on WhatsApp")
        ).to_be_enabled()
    assert page.evaluate("sessionStorage.getItem('crush.phone.luxid')") is None
    expect(page.get_by_role("link", name="Continue")).to_have_count(int(confirmed))
    for event in page.evaluate("phoneEvents"):
        assert set(event) == {"stage", "site", "channel", "reason"}
    _open(page, url)
    page.wait_for_function("() => phoneEvents.length > 0", timeout=4000)
    assert not page.evaluate("phoneEvents.some(e => e.stage.startsWith('return_'))")
