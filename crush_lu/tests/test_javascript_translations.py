"""Verify JS message coverage and the text the components actually display."""

import ast
import re
import shutil
import subprocess
from pathlib import Path

import polib
import pytest
from django.test import RequestFactory

from crush_lu.views_language import LanguageScopedJavaScriptCatalog

APP = Path(__file__).resolve().parents[1]
JS = APP / "static" / "crush_lu" / "js"
NODE = shutil.which("node")
# Match literal first arguments, including multiline calls and escaped quotes.
LITERAL = re.compile(r"""\b(?:n?gettext)\(\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""")
PLACEHOLDER = re.compile(r"%\(\w+\)s|\{\w+\}")


@pytest.mark.parametrize("language", ["de", "fr"])
def test_js_message_coverage(language):
    """Entries in django.po alone cannot be looked up by JS gettext()."""
    catalog = polib.pofile(
        str(APP / "locale" / language / "LC_MESSAGES" / "djangojs.po"),
        check_for_duplicates=True,
    )
    entries = {entry.msgid: entry for entry in catalog.translated_entries()}
    missing = set()
    for path in JS.rglob("*.js"):
        if path.name.endswith(".min.js") or "vendor" in path.parts:
            continue
        for literal in LITERAL.findall(path.read_text(encoding="utf-8")):
            key = ast.literal_eval(literal)
            if key not in entries:
                missing.add((path.name, key))
                continue
            entry = entries[key]
            for value in entry.msgstr_plural.values() or [entry.msgstr]:
                assert sorted(PLACEHOLDER.findall(key)) == sorted(
                    PLACEHOLDER.findall(value)
                ), (path.name, key, value)
    assert not missing, sorted(missing)


# Run the source files against the Django-generated JS catalog. Stub the DOM
# and sharing APIs so this never contacts a provider or sends a real message.
PROBE = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const [root, lang] = process.argv.slice(1);
const components = {}, badge = {}, de = lang === "de";
let whatsapp, shared;
const context = {
    document: {
        documentElement: {lang},
        addEventListener(name, fn) { if (name === "alpine:init") fn(); },
        getElementById(id) { return id === "voting-status-badge" ? badge : null; },
        querySelector() { return null; },
        cookie: "",
    },
    location: {},
    open(url) { whatsapp = new URL(url).searchParams.get("text"); },
    navigator: { async share(data) { shared = data; } },
    Alpine: { data(name, fn) { components[name] = fn; }, store() {} },
    fetch: async () => ({status: 429}),
};
context.window = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync(0, "utf8"), context);
for (const file of ["alpine/core", "alpine/journey", "event-voting", "phone-verification"]) {
    const source = fs.readFileSync(root + "/" + file + ".js", "utf8");
    // The tested components do not depend on the imported Alpine helpers.
    vm.runInContext(source.replace(/^import .*;$/m, ""), context);
}
const bell = components.notificationBell();
const ago = minutes => new Date(Date.now() - minutes * 60000).toISOString();
assert.equal(bell.formatRelativeTime(ago(0)), de ? "Gerade eben" : "À l'instant");
const formatter = new Intl.RelativeTimeFormat(lang, {style: "short"});
for (const [minutes, unit] of [[1, "minute"], [60, "hour"], [1440, "day"]]) {
    assert.equal(bell.formatRelativeTime(ago(minutes)), formatter.format(-1, unit));
}
const old = ago(15000);
assert.equal(bell.formatRelativeTime(old), new Date(old).toLocaleDateString(lang));
const voting = vm.runInContext("EventVotingManager.prototype", context);
voting.updateStatusBadge("waiting", false);
assert.equal(badge.textContent, de ? "Die Abstimmung beginnt gleich" : "Le vote va bientôt commencer");
const gift = components.giftShare();
gift.recipientName = "Joë & Ava";
gift.giftUrl = "https://example.org/gift/?a=1&b=2";
gift.giftCode = "R+2";
assert.equal(gift.copyButtonText, de ? "Link kopieren" : "Copier le lien");
gift.copied = true;
assert.equal(gift.copyButtonText, de ? "Kopiert!" : "Copié !");
gift.shareWhatsApp();
assert.ok(whatsapp.startsWith(de ? "Ich habe" : "J’ai créé"));
assert.ok(whatsapp.includes(gift.giftUrl));
gift.shareEmail();
const body = new URL(context.location.href).searchParams.get("body");
assert.ok(body.startsWith(de ? "Hallo " : "Bonjour "));
for (const value of [gift.recipientName, gift.giftUrl, gift.giftCode]) assert.ok(body.includes(value));
gift.shareNative();
assert.ok(shared.text.includes(gift.recipientName));
assert.ok(shared.text.startsWith(de ? "Ich habe" : "J’ai créé"));
const sms = vm.runInContext("PhoneVerification.prototype", context);
const error = sms.formatFirebaseError({code: "auth/captcha-check-failed"});
assert.ok(error.startsWith(de ? "Die Sicherheitsprüfung" : "Le contrôle de sécurité"));
const modal = components.phoneVerificationModal();
modal.channel = "whatsapp";
modal.isOpen = true;
modal.sendWhatsApp("+352123456789");
setImmediate(() => assert.ok(modal.error.startsWith(de ? "Zu viele Versuche" : "Trop de tentatives")));
"""


@pytest.mark.skipif(
    not NODE, reason="Node.js is required to exercise the JS components"
)
@pytest.mark.parametrize("language", ["de", "fr"])
def test_translated_javascript_components(language):
    view = LanguageScopedJavaScriptCatalog.as_view(packages=["crush_lu"])
    request = RequestFactory().get(f"/jsi18n/{language}/", HTTP_ACCEPT_LANGUAGE="en")
    response = view(request, lang=language)
    subprocess.run(
        [NODE, "-e", PROBE, str(JS), language],
        input=response.content,
        check=True,
        timeout=15,
    )
