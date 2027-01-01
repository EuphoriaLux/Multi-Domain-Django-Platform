// node --test crush_lu/tests/phone_challenge.test.cjs
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { setImmediate: settle } = require("node:timers/promises");
const { test } = require("node:test");
const vm = require("node:vm");

const source = name => readFileSync(join(__dirname, "../static/crush_lu/js", name), "utf8");
// The modal doesn't use the unrelated Alpine mixins. Register it without a browser or build.
const core = new vm.Script(source("alpine/core.js").replace(/^import .* from "\.\/shared\.js";/m, ""));
const firebaseHelper = new vm.Script(source("phone-verification.js"));
const phone = "+352000000000";
const code = "123456";
const token = "synthetic-token";
const pending = "crush.phone.pending";

function fixture(response, channel = "whatsapp") {
    const calls = [];
    const events = [];
    const storage = new Map([[pending, "existing challenge"]]);
    let modal;
    let signOuts = 0;
    const context = vm.createContext({
        module: { exports: {} },
        gettext: text => text,
        clearInterval() {},
        clearTimeout() {},
        setInterval: () => 1,
        setTimeout: () => 1,
        CustomEvent: class { constructor(type) { this.type = type; } },
        sessionStorage: {
            removeItem: key => storage.delete(key),
            setItem: (key, value) => storage.set(key, value),
        },
        fetch: async path => {
            calls.push(path);
            return response;
        },
        firebase: { auth: () => ({ signOut: async () => { signOuts++; } }) },
        document: {
            addEventListener(name, init) {
                if (name === "alpine:init") init();
            },
            querySelector: () => ({ dataset: { phoneScope: "scope-a" }, getAttribute: () => "" }),
            querySelectorAll: () => [],
        },
        window: {
            dispatchEvent() {},
            location: { hostname: "example.test" },
            appInsights: { trackEvent: event => events.push(event.properties) },
        },
        Alpine: {
            store() {},
            data(name, create) {
                if (name === "phoneVerificationModal") modal = create();
            },
        },
    });
    firebaseHelper.runInContext(context);
    // Exercise the real token submission and sign-out without initializing an SDK.
    const provider = Object.create(context.module.exports.prototype);
    Object.assign(provider, {
        csrfToken: "test-csrf",
        confirmationResult: { confirm: async () => ({ user: { getIdToken: async () => token } }) },
        onStateChange() {},
        onVerified() {},
        onError() {},
        sendGeneration: 0,
    });
    context.window.phoneVerification = provider;
    core.runInContext(context);
    Object.assign(modal, {
        isOpen: true, step: "code", channel, phoneNumber: phone, otpCode: code,
        resendTimer: 1, resendCountdown: 0,
    });
    return { modal, calls, events, storage, provider, signOuts: () => signOuts };
}

for (const [channel, action, status, endpoint] of [
    ["whatsapp", "sendWhatsApp", 200, "whatsapp/send"],
    ["whatsapp", "resendCode", 401, "whatsapp/send"],
    ["whatsapp", "verifyCode", 403, "whatsapp/verify"],
    ["sms", "verifyCode", 200, "mark-verified"],
]) {
    test(channel + " " + action + " recovers from session loss", async () => {
        const response = new Response("<html>sign in</html>", {
            status, headers: { "content-type": "text/html; charset=utf-8" },
        });
        if (status === 200) Object.defineProperty(response, "redirected", { value: true });
        const { modal, calls, events, storage, provider, signOuts } = fixture(response, channel);
        modal[action](phone);
        await settle();
        assert.equal(modal.step, "fallback");
        assert.match(modal.error, /Reload the page and sign in again/);
        assert.equal(modal.canFallbackToSms || modal.canFallbackToWhatsApp || modal.canResend, false);
        assert.equal(modal.otpCode + modal.phoneNumber, "");
        assert.equal(modal.resendTimer, null);
        assert.equal(storage.has(pending), false);
        assert.equal(provider.confirmationResult, null);
        assert.equal(signOuts(), channel === "sms" ? 1 : 0);
        modal.resendCode();
        modal.verifyCode();
        assert.deepEqual(calls, ["/api/phone/" + endpoint + "/"]);
        assert.equal(events.at(-1).stage, action === "verifyCode" ? "verify_failed" : "send_failed");
        assert.equal(events.at(-1).reason, "session_expired");
        for (const secret of [phone, token, code, "scope-a"]) {
            assert.equal(JSON.stringify(events).includes(secret), false);
        }
    });
}

for (const channel of ["sms", "whatsapp"]) {
    test(channel + " success clears the challenge and leaves the modal verified", async () => {
        const { modal, events, storage, signOuts } = fixture(Response.json({
            success: true, phone_verified: true, phone_number: phone,
        }), channel);
        modal.verifyCode();
        await settle();
        assert.equal(modal.step, "success");
        assert.equal(modal.otpCode, "");
        assert.equal(storage.has(pending), false);
        assert.equal(events.at(-1).stage, "verified");
        assert.equal(signOuts(), channel === "sms" ? 1 : 0);
    });
}

test("login HTML without a visible redirect also invalidates a restored challenge", async () => {
    const { modal, storage } = fixture(new Response("<html>sign in</html>", {
        headers: { "content-type": "text/html" },
    }));
    modal.restored = true;
    modal.phoneNumber = "";
    modal.verifyCode();
    await settle();
    assert.equal(modal.sessionExpired, true);
    assert.equal(storage.has(pending), false);
});

test("the plain-text CSRF failure clears a stale challenge without disclosing details", async () => {
    const { modal, storage, events } = fixture(new Response(
        "CSRF verification failed. Reason: synthetic detail. Please refresh the page and try again.",
        { status: 403, headers: { "content-type": "text/plain" } },
    ));
    modal.verifyCode();
    await settle();
    assert.equal(modal.sessionExpired, true);
    assert.equal(storage.has(pending), false);
    assert.equal(events.at(-1).reason, "session_expired");
    assert.doesNotMatch(JSON.stringify(events) + modal.error, /synthetic detail/);
});

test("other plain-text 403 errors do not end a challenge", async () => {
    const { modal, storage } = fixture(new Response("Forbidden", { status: 403 }));
    modal.verifyCode();
    await settle();
    assert.equal(modal.sessionExpired, false);
    assert.equal(storage.has(pending), true);
});

test("JSON rejections stay retryable and rotate CSRF tokens", async () => {
    const { modal, provider, storage } = fixture(Response.json({
        error_code: "otp_invalid", error: "Try a different code", csrfToken: "refreshed",
    }, { status: 403 }));
    modal.verifyCode();
    await settle();
    assert.equal(modal.step, "code");
    assert.equal(modal.error, "Try a different code");
    assert.equal(provider.csrfToken, "refreshed");
    assert.equal(storage.has(pending), true);
});

test("throttling is distinct from an invalid code or lost session", async () => {
    const { modal, events } = fixture(new Response("", { status: 429 }));
    modal.verifyCode();
    await settle();
    assert.equal(modal.step, "code");
    assert.match(modal.error, /Too many attempts/);
    assert.equal(events.at(-1).reason, "rate_limit");
});

test("malformed backend response doesn't blame the entered code", async () => {
    const { modal, events } = fixture(new Response("Bad gateway", { status: 502 }));
    modal.verifyCode();
    await settle();
    assert.equal(modal.step, "code");
    assert.match(modal.error, /Verification failed/);
    assert.equal(events.at(-1).reason, "backend_rejected");
});

test("ordinary WhatsApp failure still offers eligible SMS fallback", async () => {
    const { modal } = fixture(Response.json({ error_code: "not_on_whatsapp" }, { status: 400 }));
    modal.sendWhatsApp(phone);
    await settle();
    assert.equal(modal.step, "fallback");
    assert.equal(modal.canFallbackToSms, true);
});

test("a late login response cannot cancel a newer challenge", async () => {
    const { modal, storage } = fixture(new Response("", { status: 401 }));
    modal.verifyCode();
    modal.flowGeneration++;
    modal.step = "code";
    await settle();
    assert.equal(modal.step, "code");
    assert.equal(storage.has(pending), true);
});
