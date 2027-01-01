"""OTP focus regression using the real partial and shipped CSP Alpine bundle.

Only delivery/verification responses are simulated; all dialog transitions,
digit handlers and focus behavior execute the production core.min.js.
"""

import json
from pathlib import Path

import pytest
from django.template import Context, Template
from django.utils import translation

pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402

pytestmark = [pytest.mark.playwright, pytest.mark.axe_smoke]
ROOT = Path(__file__).resolve().parents[2]
JS_ROOT = ROOT / "crush_lu/static/crush_lu/js"
PHONE = "+352621123456"
DIALOG = "[x-data='phoneVerificationModal']"

BOOTSTRAP = """
window.gettext = message => message;
window.phoneVerification = {
    csrfToken: 'test-token',
    verifyCode() {
        return new Promise(resolve => { window.finishSmsVerification = resolve; });
    },
    sendVerificationCode() {
        return new Promise(resolve => { window.finishSmsSend = resolve; });
    },
    getFailureCount() { return 0; },
};
document.getElementById('sms-opener').addEventListener('click', event => {
    event.currentTarget.dispatchEvent(new CustomEvent('open-phone-modal', {bubbles: true}));
});
document.getElementById('whatsapp-opener').addEventListener('click', event => {
    event.currentTarget.dispatchEvent(new CustomEvent('open-whatsapp-modal', {
        bubbles: true, detail: '+352621123456',
    }));
});
"""


def _page(page, *, native=True, scope="", provider=False):
    with translation.override("en"):
        modal = Template(
            '{% include "crush_lu/includes/phone_otp_modal.html" %}'
        ).render(Context({}))
    html = (
        '<!doctype html><html lang="en"><head></head><body>'
        f'<section data-phone-scope="{scope}" data-verified="false"></section>'
        '<button id="sms-opener">Verify by SMS</button>'
        '<button id="whatsapp-opener">Verify by WhatsApp</button>'
        '<a href="#" id="outside-link">Outside link</a>' + modal + "</body></html>"
    )
    page.route(
        "https://otp.test/",
        lambda route: route.fulfill(content_type="text/html", body=html),
    )
    page.goto("https://otp.test/")
    page.add_style_tag(
        content=(ROOT / "crush_lu/static/crush_lu/css/tailwind.css").read_text(
            encoding="utf-8"
        )
    )
    page.add_style_tag(content="[x-cloak] { display: none !important; }")
    if not native:
        page.add_script_tag(
            content="HTMLDialogElement.prototype.showModal = undefined;"
        )
    page.add_script_tag(content=BOOTSTRAP)
    page.evaluate(
        "window.events = []; window.appInsights = {trackEvent: e => events.push(e)}"
    )
    if provider:
        page.add_script_tag(path=str(JS_ROOT / "phone-verification.js"))
        page.evaluate("""() => {
            const auth = {
                signInWithCredential: async cred => {
                    window.credentialUsed = cred;
                    return {user: {getIdToken: async () => 'synthetic-token'}};
                },
                signOut: async () => {},
            };
            window.firebase = {apps: [{}], auth: () => auth};
            firebase.auth.PhoneAuthProvider = {credential: (id, code) => ({id, code})};
            window.phoneVerification = new PhoneVerification({
                firebaseConfig: {apiKey: 'mock', projectId: 'mock'},
            });
        }""")
    page.add_script_tag(path=str(JS_ROOT / "alpine/core.min.js"))
    page.add_script_tag(path=str(JS_ROOT / "vendor/alpinejs-csp-3.13.3.min.js"))
    page.wait_for_function(
        'window.Alpine && Alpine.$data(document.querySelector("' + DIALOG + '"))'
    )
    return page.locator(DIALOG)


def _code_sent(page):
    page.evaluate(
        'phone => Alpine.$data(document.querySelector("' + DIALOG + '"))'
        ".showCodeStep(phone)",
        PHONE,
    )
    expect(page.locator("#otp-0")).to_be_focused()


def _fill_code(page):
    page.keyboard.insert_text("123456")


def test_named_dialog_contains_focus_and_escape_restores_opener(page):
    dialog = _page(page)
    page.evaluate("document.body.style.overflow = 'scroll'")
    opener = page.locator("#sms-opener")
    opener.click()
    expect(page.get_by_role("dialog", name="Verify Your Phone")).to_be_visible()
    close = dialog.get_by_role("button", name="Close", exact=True)
    expect(close).to_be_focused()
    _code_sent(page)
    page.keyboard.press("Shift+Tab")
    expect(close).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#otp-0")).to_be_focused()
    page.keyboard.press("Tab")
    expect(close).to_be_focused()
    page.locator("#outside-link").evaluate("element => element.focus()")
    expect(close).to_be_focused()

    # A repeated open event resets the flow without replacing the opener
    # with whatever control currently has focus inside the dialog.
    page.evaluate("window.dispatchEvent(new CustomEvent('open-phone-modal'))")
    expect(close).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    assert page.evaluate("document.body.style.overflow") == "scroll"


def test_sms_verifying_and_recoverable_error_keep_focus_in_visible_step(page):
    dialog = _page(page)
    page.locator("#sms-opener").click()
    _code_sent(page)
    _fill_code(page)
    expect(dialog.get_by_role("button", name="Close", exact=True)).to_be_focused()
    expect(page.locator("#otp-0")).to_be_hidden()
    page.evaluate("finishSmsVerification({success: false, error: 'Incorrect code'})")
    expect(page.locator("#otp-0")).to_be_focused()
    expect(dialog.get_by_role("alert")).to_have_text("Incorrect code")
    expect(page.locator("#otp-0")).to_have_value("")
    dialog.get_by_role("button", name="Close", exact=True).click()
    expect(page.locator("#sms-opener")).to_be_focused()


def test_sms_success_announces_completion_then_restores_opener(page):
    dialog = _page(page)
    page.locator("#sms-opener").click()
    _code_sent(page)
    _fill_code(page)
    page.evaluate(
        "phone => finishSmsVerification({success: true, phone_number: phone})", PHONE
    )
    expect(dialog.get_by_role("heading", name="Phone Verified!")).to_be_focused()
    expect(dialog).to_be_hidden()
    expect(page.locator("#sms-opener")).to_be_focused()


def test_whatsapp_send_error_focuses_fallback_and_cancel_restores_opener(page):
    page.route(
        "https://otp.test/api/phone/whatsapp/send/",
        lambda route: route.fulfill(
            content_type="application/json",
            body=json.dumps({"success": False, "error": "Delivery unavailable"}),
        ),
    )
    dialog = _page(page)
    opener = page.locator("#whatsapp-opener")
    opener.click()
    expect(dialog.get_by_role("button", name="Verify by SMS instead")).to_be_focused()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()


def test_whatsapp_code_error_returns_focus_to_first_digit(page):
    page.route(
        "https://otp.test/api/phone/whatsapp/send/",
        lambda route: route.fulfill(
            content_type="application/json", body=json.dumps({"success": True})
        ),
    )
    page.route(
        "https://otp.test/api/phone/whatsapp/verify/",
        lambda route: route.fulfill(
            content_type="application/json",
            body=json.dumps({"success": False, "error": "Incorrect code"}),
        ),
    )
    dialog = _page(page)
    page.locator("#whatsapp-opener").click()
    expect(page.locator("#otp-0")).to_be_focused()
    _fill_code(page)
    expect(dialog.get_by_role("alert")).to_have_text("Incorrect code")
    expect(page.locator("#otp-0")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#whatsapp-opener")).to_be_focused()


def test_native_close_cleans_up_and_restores_focus(page):
    dialog = _page(page)
    page.locator("#sms-opener").click()
    _code_sent(page)
    page.locator(DIALOG).evaluate("element => element.close()")
    # Native close hides the dialog and restores browser focus immediately;
    # Alpine clears the scroll lock when the queued close event is delivered.
    page.wait_for_function(
        '!Alpine.$data(document.querySelector("' + DIALOG + '")).isOpen'
    )
    expect(dialog).to_be_hidden()
    expect(page.locator("#sms-opener")).to_be_focused()
    assert page.evaluate("document.body.style.overflow") == ""


def test_late_initial_code_callback_does_not_restart_closed_dialog(page):
    dialog = _page(page)
    page.locator("#sms-opener").click()
    page.keyboard.press("Escape")
    page.evaluate(
        'phone => Alpine.$data(document.querySelector("' + DIALOG + '"))'
        ".showCodeStep(phone)",
        PHONE,
    )
    expect(dialog).to_be_hidden()
    assert (
        page.evaluate(
            'Alpine.$data(document.querySelector("' + DIALOG + '")).resendTimer'
        )
        is None
    )


@pytest.mark.parametrize("native", [True, False])
def test_escape_during_sms_sending_restores_opener(page, native):
    dialog = _page(page, native=native)
    opener = page.locator("#sms-opener")
    opener.click()
    expect(dialog).to_have_attribute("aria-modal", "false")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()


def test_webview_fallback_contains_focus_and_restores_background(page):
    dialog = _page(page, native=False)
    page.locator("#outside-link").evaluate(
        "element => element.setAttribute('aria-hidden', 'false')"
    )
    opener = page.locator("#sms-opener")
    opener.click()
    expect(page.get_by_role("dialog", name="Verify Your Phone")).to_be_visible()
    _code_sent(page)
    expect(opener).to_have_attribute("inert", "")
    expect(opener).to_have_attribute("aria-hidden", "true")
    close = dialog.get_by_role("button", name="Close", exact=True)
    page.keyboard.press("Shift+Tab")
    expect(close).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#otp-0")).to_be_focused()
    page.keyboard.press("Tab")
    expect(close).to_be_focused()
    # Simulate an older WebView without inert support: the manual focus guard
    # still redirects a programmatic attempt to leave the overlay.
    page.locator("#outside-link").evaluate(
        "element => { element.removeAttribute('inert'); element.focus(); }"
    )
    expect(page.locator("#otp-0")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    assert opener.get_attribute("inert") is None
    assert opener.get_attribute("aria-hidden") is None
    expect(page.locator("#outside-link")).to_have_attribute("aria-hidden", "false")


def test_sms_challenge_iframe_is_usable_during_initial_send_and_resend(page):
    dialog = _page(page)
    page.route(
        "https://challenge.test/",
        lambda route: route.fulfill(
            content_type="text/html", body="<button>Complete challenge</button>"
        ),
    )
    page.locator("#sms-opener").click()
    page.evaluate("""
        const challenge = document.createElement('iframe');
        challenge.id = 'challenge';
        challenge.src = 'https://challenge.test/';
        challenge.style.cssText = 'position:fixed;top:0;left:0;z-index:2147483647';
        document.body.appendChild(challenge);
    """)
    challenge_button = page.frame_locator("#challenge").get_by_role("button")
    # An outside click during the challenge must not discard the SMS flow.
    page.evaluate("document.body.click()")
    expect(dialog).to_be_visible()
    challenge_button.click()
    expect(page.locator("#challenge")).to_be_focused()
    expect(dialog).to_have_attribute("aria-modal", "false")
    _code_sent(page)
    expect(dialog).to_have_attribute("aria-modal", "true")
    page.locator("#challenge").evaluate("element => element.focus()")
    expect(page.locator("#otp-0")).to_be_focused()
    page.evaluate(
        'Alpine.$data(document.querySelector("' + DIALOG + '")).resendCountdown = 0'
    )
    dialog.get_by_role("button", name="Resend Code", exact=True).click()
    expect(dialog).to_have_attribute("aria-modal", "false")
    # An outside click during the challenge must not discard the SMS flow.
    page.evaluate("document.body.click()")
    expect(dialog).to_be_visible()
    challenge_button.click()
    expect(page.locator("#challenge")).to_be_focused()
    _code_sent(page)
    expect(dialog).to_have_attribute("aria-modal", "true")


@pytest.mark.parametrize("result", [{"success": False}, {"success": True}])
def test_late_verification_response_does_not_take_over_reopened_dialog(page, result):
    dialog = _page(page)
    page.locator("#sms-opener").click()
    _code_sent(page)
    _fill_code(page)
    page.keyboard.press("Escape")
    page.locator("#sms-opener").click()
    page.evaluate(
        "result => finishSmsVerification(result)",
        dict(result, error="Old error", phone_number=PHONE),
    )
    expect(dialog.locator('[x-show="isSendingStep"]')).to_be_visible()
    expect(dialog.get_by_role("button", name="Close", exact=True)).to_be_focused()
    page.wait_for_timeout(2100)  # Past the previous flow's success-close deadline.
    expect(dialog).to_be_visible()


def test_success_close_timer_does_not_close_a_new_flow(page):
    dialog = _page(page)
    page.locator("#sms-opener").click()
    _code_sent(page)
    _fill_code(page)
    page.evaluate(
        "phone => finishSmsVerification({success: true, phone_number: phone})", PHONE
    )
    expect(dialog.get_by_role("heading", name="Phone Verified!")).to_be_focused()
    page.keyboard.press("Escape")
    page.locator("#sms-opener").click()
    page.wait_for_timeout(2100)
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Close", exact=True)).to_be_focused()


@pytest.mark.parametrize("method", ["typing", "paste", "keyboard_suggestion"])
def test_code_entry_submits_once_without_logging_input(page, method):
    _page(page, scope="session-test")
    page.locator("#sms-opener").click()
    _code_sent(page)
    if method == "typing":
        page.keyboard.type("123456")
    elif method == "paste":
        page.evaluate("""() => {
            const data = new DataTransfer();
            data.setData("text/plain", "123 456");
            document.activeElement.dispatchEvent(new ClipboardEvent("paste", {
                clipboardData: data, cancelable: true, bubbles: true,
            }));
        }""")
    else:
        _fill_code(page)
    page.wait_for_function("typeof finishSmsVerification === 'function'")
    page.evaluate("""finishSmsVerification({
        success: false, error: 'wrong', error_code: 'secret-provider-detail'
    })""")
    expect(page.locator("#otp-0")).to_have_value("")
    events = page.evaluate("events")
    assert [e["properties"]["stage"] for e in events] == [
        "send_accepted",
        "code_started",
        "verify_requested",
        "verify_failed",
    ]
    assert events[-1]["properties"]["reason"] == "other"
    for private in [PHONE, "123456", "secret-provider-detail", "session-test"]:
        assert private not in json.dumps(events)


def test_sms_reload_uses_original_firebase_challenge_and_server_check(page):
    _page(page, scope="test-session")
    page.locator("#sms-opener").click()
    page.evaluate("phoneVerification.confirmationResult = {verificationId: 'test-id'}")
    _code_sent(page)
    page.keyboard.type("987")
    saved = page.evaluate("sessionStorage.getItem('crush.phone.pending')")
    pending = json.loads(saved)
    assert set(pending) == {"scope", "verificationId", "channel", "expires"}
    assert pending["verificationId"] == "test-id"
    page.route(
        "**/api/phone/mark-verified/",
        lambda route: route.fulfill(json={"success": True, "phone_number": PHONE}),
    )
    dialog = _page(page, scope="test-session", provider=True)
    expect(page.locator("#otp-0")).to_be_focused()
    expect(page.locator("#otp-0")).to_have_value("")
    with page.expect_request("**/api/phone/mark-verified/") as request:
        _fill_code(page)
    assert request.value.post_data_json == {"idToken": "synthetic-token"}
    assert page.evaluate("credentialUsed") == {"id": "test-id", "code": "123456"}
    expect(dialog.get_by_text("Phone Verified!")).to_be_visible()
    assert page.evaluate("sessionStorage.getItem('crush.phone.pending')") is None
    assert "test-id" not in page.evaluate("JSON.stringify(events)")


@pytest.mark.parametrize("mode", ["restore", "expired", "different_login", "cancel"])
def test_whatsapp_reload_never_auto_sends(page, mode):
    sends = []

    def issue(route):
        sends.append(1)
        route.fulfill(json={"success": True, "ttl_minutes": 3})

    page.route("**/api/phone/whatsapp/send/", issue)
    _page(page, scope="original")
    page.locator("#whatsapp-opener").click()
    expect(page.locator("#otp-0")).to_be_focused()
    if mode == "expired":
        page.evaluate("""() => {
            const key = 'crush.phone.pending';
            const saved = JSON.parse(sessionStorage.getItem(key));
            saved.expires = Date.now() - 1;
            sessionStorage.setItem(key, JSON.stringify(saved));
        }""")
    if mode == "cancel":
        page.keyboard.press("Escape")
    dialog = _page(page, scope="different" if mode == "different_login" else "original")
    if mode == "restore":
        expect(page.locator("#otp-0")).to_be_focused()
        page.route(
            "**/api/phone/whatsapp/verify/",
            lambda route: route.fulfill(
                json={"success": True, "phone_verified": True, "phone_number": PHONE}
            ),
        )
        _fill_code(page)
        expect(dialog.get_by_text("Phone Verified!")).to_be_visible()
    else:
        expect(dialog).to_be_hidden()
    assert sends == [1]
    assert page.evaluate("sessionStorage.getItem('crush.phone.pending')") is None


@pytest.mark.parametrize(
    "prefix", ["31", "41", "43", "39", "44", "353", "1", "46", "213"]
)
def test_sms_unsupported_destination_never_calls_provider(page, prefix):
    dialog = _page(page, scope="test")
    phone = f"+{prefix}612345678"
    page.evaluate(
        "phone => dispatchEvent(new CustomEvent('open-phone-modal', {detail: phone}))",
        phone,
    )
    expect(dialog.get_by_role("alert")).to_contain_text("unavailable for this country")
    expect(page.locator("#otp-0")).to_be_hidden()
    assert not page.evaluate("Boolean(window.finishSmsSend)")
    events = page.evaluate("events.map(e => e.properties)")
    assert events[-1]["reason"] == "unsupported_region"
    assert phone not in json.dumps(events)


@pytest.mark.parametrize("prefix", ["352", "32", "33", "49", "34", "351"])
def test_sms_failed_offers_only_eligible_whatsapp(page, prefix):
    dialog = _page(page, scope="test")
    page.locator("[data-phone-scope]").evaluate(
        "el => el.dataset.whatsappCountryCodes = '352,32,33,49'"
    )
    phone = f"+{prefix}612345678"
    page.evaluate(
        "phone => dispatchEvent(new CustomEvent('open-phone-modal', {detail: phone}))",
        phone,
    )
    page.evaluate("""finishSmsSend({
        success:false, error:'Try another method', error_code:'auth/operation-not-allowed'
    })""")
    expect(dialog.get_by_role("alert")).to_contain_text("Try another method")
    expect(page.locator("#otp-0")).to_be_hidden()
    option = dialog.get_by_role("button", name="Verify by WhatsApp instead")
    if prefix in ("34", "351"):
        expect(option).to_be_hidden()
        return
    expect(option).to_be_focused()
    page.route(
        "**/api/phone/whatsapp/send/",
        lambda route: route.fulfill(json={"success": True}),
    )
    with page.expect_request("**/api/phone/whatsapp/send/") as request:
        option.click()
    assert request.value.post_data_json["phone_number"] == phone
    expect(page.locator("#otp-0")).to_be_focused()
    events = page.evaluate("events.map(e => e.properties)")
    assert [e["stage"] for e in events] == [
        "send_requested",
        "send_failed",
        "fallback_offered",
        "fallback_selected",
        "send_requested",
        "send_accepted",
    ]
    assert events[2]["channel"] == events[3]["channel"] == "whatsapp"
    assert phone not in json.dumps(events)


def test_whatsapp_only_country_never_offers_sms(page):
    dialog = _page(page, scope="test")
    page.locator("[data-phone-scope]").evaluate(
        "el => el.dataset.whatsappCountryCodes = '31'"
    )
    page.route(
        "**/api/phone/whatsapp/send/",
        lambda route: route.fulfill(
            json={"success": False, "error_code": "not_on_whatsapp", "error": "Try SMS"}
        ),
    )
    page.evaluate("""dispatchEvent(new CustomEvent('open-whatsapp-modal',
        {detail: '+31612345678'}))""")
    expect(dialog.get_by_role("alert")).to_contain_text("Could not send")
    expect(dialog.get_by_role("button", name="Verify by SMS instead")).to_be_hidden()
    assert "fallback_offered" not in page.evaluate(
        "events.map(e => e.properties.stage)"
    )
