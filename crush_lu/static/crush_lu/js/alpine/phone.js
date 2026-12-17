// Only the onboarding page renders a session scope. Do not send it to analytics.
const key = "crush.phone.pending";
const scopeNode = () => document.querySelector("[data-phone-scope]");

const reasons = new Set([
    "backend_rejected",
    "missing_phone",
    "invalid_number",
    "phone_already_in_use",
    "rate_limit",
    "network",
    "otp_expired",
    "otp_invalid",
    "whatsapp_country_not_supported",
    "not_on_whatsapp",
    "auth/invalid-verification-code",
    "auth/code-expired",
    "auth/invalid-phone-number",
    "auth/too-many-requests",
    "auth/quota-exceeded",
    "auth/captcha-check-failed",
    "auth/network-request-failed",
    "auth/operation-not-allowed",
    "provider_unavailable",
]);

export function trackPhone(stage, channel = "none", reason = "") {
    if (!scopeNode()) return;
    try {
        window.appInsights?.trackEvent({
            name: "onboarding_phone",
            properties: {
                stage,
                site: window.location.hostname,
                channel: ["sms", "whatsapp", "luxid"].includes(channel)
                    ? channel
                    : "none",
                reason: reason ? (reasons.has(reason) ? reason : "other") : "",
            },
        });
    } catch {
        // A missing or blocked analytics SDK must never interrupt verification.
    }
}

export function forgetChallenge() {
    try {
        sessionStorage.removeItem(key);
    } catch {
        // Storage is optional.
    }
}

export function saveChallenge(channel, phone, ttlMinutes) {
    const scope = scopeNode()?.dataset.phoneScope;
    const verificationId =
        channel === "sms"
            ? window.phoneVerification?.confirmationResult?.verificationId
            : null;
    if (!scope || (channel === "sms" && !verificationId)) return;
    try {
        sessionStorage.setItem(
            key,
            JSON.stringify({
                scope,
                channel,
                verificationId,
                suffix: phone.slice(-2),
                expires: Date.now() + Math.min(ttlMinutes, 10) * 60000,
            }),
        );
    } catch {
        trackPhone("storage_unavailable", channel);
    }
}

export function pendingChallenge() {
    const node = scopeNode();
    if (!node) return null;
    try {
        const saved = JSON.parse(sessionStorage.getItem(key));
        if (!saved) return null;
        if (
            node.dataset.verified === "false" &&
            node.dataset.phoneScope &&
            saved.scope === node.dataset.phoneScope &&
            ["sms", "whatsapp"].includes(saved.channel) &&
            /^\d{2}$/.test(saved.suffix) &&
            saved.expires > Date.now() &&
            saved.expires <= Date.now() + 600000
        )
            return saved;
        if (saved.expires <= Date.now()) trackPhone("expired", saved.channel);
    } catch {
        // Corrupt or unavailable storage falls back to a normal new attempt.
    }
    forgetChallenge();
    return null;
}
