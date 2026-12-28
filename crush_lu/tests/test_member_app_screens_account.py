"""Account, own data and help in the member app
(``crush_lu/api_member_app_screens_account.py``)."""

import json
import os

import pytest
from allauth.socialaccount.models import SocialAccount
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.models import (
    AndroidAppDevice,
    CrushProfile,
    CrushSiteConfig,
    EmailPreference,
    UserBlock,
    UserDataConsent,
)
from crush_lu.tests.test_crush_connect import _make_user
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES, UA
from crush_lu.tests.test_member_app_screens import (
    _address,
    _app,
    _assert_page_says,
    _get,
    _kind,
    _post,
    _send,
    _tap,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

SETTINGS = "/en/id/account/?sub=settings"
SECTION = "/en/id/profile/?section=account&sub="
NOTIFICATIONS = "/en/id/account/?sub=notifications"
DANGER = "/en/id/data/"
DATA = "/en/id/data/gdpr/"
BREAK = "/en/id/data/take-a-break/"
DELETE = "/en/id/data/delete-profile/"
SET_PASSWORD = "/en/id/account/password/"
CHANGE_PASSWORD = "/accounts/password/change/"
BANNED = "/en/account/banned/"
CONSENT = "/en/consent/confirm/"
BLOCKED = "/en/settings/blocked/"
SUPPORT = "/en/support/"
PHRASE = "correct horse battery 9"


@pytest.fixture(autouse=True)
def app_on(settings, monkeypatch):
    cache.clear()
    monkeypatch.setattr(
        "crush_lu.context_processors._site_config_cache", {"config": None}
    )
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def lea():
    user = _make_user(username="lea", gender="F", preferred_genders=["M"])
    user.set_password(PHRASE)
    user.save()
    CrushProfile.objects.filter(user=user).update(
        phone_number="+352621000111", phone_verified=True
    )
    return user


@pytest.fixture
def linked(lea):
    return SocialAccount.objects.create(
        user=lea, provider="google", uid="g-1", extra_data={"email": "lea@example.com"}
    )


def _switches(screen):
    return {
        item["title"]: item
        for block in _kind(screen, "switches")
        for item in block["items"]
    }


def _flip(app, switch, value):
    return _send(app, switch["send"], {**switch["data"], "value": value})


def _ban(user, reason):
    UserDataConsent.objects.update_or_create(
        user=user,
        defaults={
            "powerup_consent_given": True,
            "crushlu_consent_given": reason not in ("user_deletion",),
            "crushlu_banned": True,
            "crushlu_ban_reason": reason,
            "crushlu_ban_date": timezone.now(),
        },
    )
    client = Client(HTTP_USER_AGENT=UA["android"])
    client.force_login(user)
    return client


# --------------------------------------------------------------------------
# The same words as the website
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize(
    "path",
    [
        SETTINGS,
        NOTIFICATIONS,
        DANGER,
        DATA,
        BREAK,
        DELETE,
        BLOCKED,
        SUPPORT,
        CHANGE_PASSWORD,
    ],
)
def test_a_screen_says_what_the_page_says(lea, linked, path, platform, language):
    CrushSiteConfig.objects.update_or_create(
        pk=1, defaults={"whatsapp_enabled": True, "whatsapp_number": "352621000222"}
    )
    UserBlock.objects.create(
        blocker=lea, blocked=_make_user(username="max"), reason="not_interested"
    )
    screen = _get(_app(lea, platform), path, language)
    # The page's question calls LuxID by its technical name.
    but = {
        action["question"]["text"]
        for block in _kind(screen, "rows")
        for item in block["items"]
        for action in item["actions"]
        if item["title"] == "LuxID"
    }
    _assert_page_says(lea, path, screen, language, platform, but)


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_first_password_says_what_the_page_says(lea, linked, language):
    lea.set_unusable_password()
    lea.save()
    # The way to the password, and then the password itself.
    for path in (SETTINGS, SET_PASSWORD):
        screen = _get(_app(lea), path, language)
        but = {
            action["question"]["text"]
            for block in _kind(screen, "rows")
            for item in block["items"]
            for action in item["actions"]
        }
        _assert_page_says(lea, path, screen, language, but=but)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "reason", ["user_deletion", "deletion_in_progress", "admin_action"]
)
def test_an_account_that_is_shut_out_says_what_the_page_says(lea, reason, language):
    app = _ban(lea, reason)
    screen = _get(app, BANNED, language)
    _assert_page_says(lea, BANNED, screen, language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_consent_says_what_the_page_says(lea, language):
    UserDataConsent.objects.filter(user=lea).delete()
    client = Client(HTTP_USER_AGENT=UA["android"])
    client.force_login(lea)
    screen = _get(client, CONSENT, language)
    _assert_page_says(lea, CONSENT, screen, language)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["/en/id/account/", "/en/id/account/?sub=other", "/en/profile/edit/"],
)
def test_the_list_of_the_account_is_a_screen_of_the_app(lea, path):
    response = _app(lea).get(_address(path))
    assert (response.status_code, response.json()) == (404, {"code": "no_screen"})


@pytest.mark.parametrize("page", ["/en/profile/edit/", "/en/id/profile/"])
def test_the_other_addresses_of_a_section(lea, page):
    screen = _get(_app(lea), f"{page}?section=account&sub=settings")
    assert screen["title"] == "Account Settings"


def test_disconnecting_an_account(lea, linked):
    app = _app(lea)
    disconnect = next(
        item["actions"][0]
        for item in _kind(_get(app, SETTINGS), "rows")[0]["items"]
        if item["title"] == "Google"
    )
    answer = _send(app, disconnect["send"], disconnect["data"])
    assert answer["message"] == "Google account has been disconnected."
    assert not SocialAccount.objects.filter(pk=linked.pk).exists()
    # Twice, or the account of somebody else.
    again = _post(app, SETTINGS, disconnect["data"])
    assert (again.status_code, again.json()["message"]) == (
        409,
        "Social account not found.",
    )


def test_the_last_way_to_sign_in_stays(lea, linked):
    SocialAccount.objects.filter(user=lea).exclude(pk=linked.pk).delete()
    lea.set_unusable_password()
    lea.save()
    app = _app(lea)
    [row] = _kind(_get(app, SETTINGS), "rows")[0]["items"]
    assert (row["note"], row["actions"]) == ("Required", [])
    assert _post(app, SETTINGS, {"disconnect": linked.pk}).status_code == 409
    assert SocialAccount.objects.filter(pk=linked.pk).exists()


def test_switches_for_emails(lea):
    app = _app(lea)
    marketing = _switches(_get(app, NOTIFICATIONS))["Marketing & Promotions"]
    assert _flip(app, marketing, not marketing["isOn"])["message"] is None
    saved = EmailPreference.objects.get(user=lea)
    assert saved.email_marketing is saved.email_newsletter is not marketing["isOn"]


def test_whatsapp_needs_a_verified_number(lea):
    app = _app(lea)
    switch = _switches(_get(app, NOTIFICATIONS))["Enable WhatsApp Notifications"]
    assert _flip(app, switch, True)["message"]
    assert EmailPreference.objects.get(user=lea).whatsapp_opt_in
    _flip(app, switch, False)

    CrushProfile.objects.filter(user=lea).update(phone_verified=False)
    assert "Enable WhatsApp Notifications" not in _switches(_get(app, NOTIFICATIONS))
    refused = _post(app, NOTIFICATIONS, {**switch["data"], "value": True})
    assert refused.status_code == 409
    assert not EmailPreference.objects.get(user=lea).whatsapp_opt_in


def _phone(user, name):
    return AndroidAppDevice.objects.create(
        user=user,
        device_name=name,
        registration_token=f"token-{name}",
        last_seen_at=timezone.now(),
    )


def test_switches_for_the_alerts_of_a_phone(lea):
    mine, other = _phone(lea, "Pixel"), _phone(_make_user(username="max"), "Galaxy")
    app = _app(lea)
    screen = _get(app, NOTIFICATIONS)
    assert len(_kind(screen, "phoneAlerts")) == 1
    [_mails, _whatsapp, phone] = _kind(screen, "switches")
    switch = phone["items"][0]
    assert (switch["title"], switch["isOn"]) == ("New Messages", True)
    _flip(app, switch, False)
    mine.refresh_from_db()
    assert not mine.notify_new_messages
    assert mine.notify_event_reminders

    theirs = {**switch["data"], "device": other.pk, "value": False}
    assert _post(app, NOTIFICATIONS, theirs).status_code == 404
    other.refresh_from_db()
    assert other.notify_new_messages


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"preference": "email_marketing"},
        {"preference": "email_marketing", "value": "no"},
        {"preference": "user_id", "value": True},
        {"preference": "newMessages", "value": True},
        {"preference": "email_marketing", "device": 1, "value": "x"},
    ],
)
def test_no_other_switches(lea, data):
    assert _post(_app(lea), NOTIFICATIONS, data).status_code == 400


# --------------------------------------------------------------------------
# Passwords
# --------------------------------------------------------------------------


def test_a_first_password(lea, linked):
    lea.set_unusable_password()
    lea.save()
    app = _app(lea)
    wrong = _send(app, SET_PASSWORD, {"password1": PHRASE, "password2": "x"})
    form = _kind(wrong["screen"], "form")[0]
    fields = form["sections"][0]["fields"]
    assert form["error"] or any(field["error"] for field in fields)
    assert PHRASE not in json.dumps(wrong)

    answer = _send(app, SET_PASSWORD, {"password1": PHRASE, "password2": PHRASE})
    assert (answer["back"], answer["message"][:29]) == (
        True,
        "Password set successfully! Yo",
    )
    lea.refresh_from_db()
    assert lea.check_password(PHRASE)
    # Still signed in, and it can't be set a second time.
    assert _get(app, SET_PASSWORD)["path"] == f"{SECTION}settings"


def test_changing_the_password(lea):
    app = _app(lea)
    new = {"password1": f"{PHRASE}2", "password2": f"{PHRASE}2"}
    wrong = _send(app, CHANGE_PASSWORD, {"oldpassword": "nope", **new})
    fields = _kind(wrong["screen"], "form")[0]["sections"][0]["fields"]
    assert fields[0]["error"] and not fields[1]["error"]
    assert {field["value"] for field in fields} == {""}

    answer = _send(app, CHANGE_PASSWORD, {"oldpassword": PHRASE, **new})
    assert answer["back"]
    lea.refresh_from_db()
    assert lea.check_password(f"{PHRASE}2")
    # The session goes on.
    assert _get(app, SETTINGS)["title"] == "Account Settings"


def test_guessing_the_password_is_slowed_down(lea, settings):
    settings.ACCOUNT_RATE_LIMITS = {"change_password": "2/m/user"}
    app = _app(lea)
    guess = {"oldpassword": "nope", "password1": "x", "password2": "x"}
    answers = [_post(app, CHANGE_PASSWORD, guess).status_code for _ in range(3)]
    assert answers == [200, 200, 409]


def test_changing_needs_a_password(lea):
    lea.set_unusable_password()
    lea.save()
    assert _get(_app(lea), CHANGE_PASSWORD)["path"] == SET_PASSWORD


# --------------------------------------------------------------------------
# Own data
# --------------------------------------------------------------------------


def test_taking_a_break(lea):
    app = _app(lea)
    answer = _tap(app, _get(app, BREAK), "Take a Break")
    assert answer["back"] and answer["message"].startswith("You're taking a break.")
    assert CrushProfile.objects.get(user=lea).is_on_break
    assert _get(app, BREAK)["path"] == f"{SECTION}danger"
    assert _kind(_get(app, DANGER), "chips")[0]["items"] == ["Currently on a break"]


def test_deleting_the_profile_only(lea):
    app = _app(lea)
    submit = _kind(_get(app, DELETE), "form")[0]["submit"]
    assert submit["question"]["yes"] == "Delete profile"
    for sent in ({}, {"confirm_email": "other@example.com"}):
        assert _post(app, DELETE, sent).status_code == 409
    assert CrushProfile.objects.filter(user=lea).exists()

    answer = _send(app, submit["send"], {"confirm_email": f" {lea.email} "})
    assert answer["path"] == BANNED
    assert not CrushProfile.objects.filter(user=lea).exists()
    # They stay signed in, and can come back.
    screen = _get(app, BANNED)
    assert screen["title"] == "You left Crush.lu"
    refused = _post(app, BANNED, {"marketing_consent": True})
    assert refused.status_code == 409
    answer = _send(app, BANNED, {"crushlu_consent": True, "marketing_consent": False})
    assert answer["path"].startswith("/en/")
    consent = UserDataConsent.objects.get(user=lea)
    assert consent.crushlu_consent_given and not consent.crushlu_banned
    assert not consent.marketing_consent


def test_deleting_everything(lea):
    app = _app(lea)
    [form] = _kind(_get(app, DATA), "form")
    submit = form["submit"]
    wrong = {**submit["data"], "confirm_email": "x"}
    assert _post(app, DATA, wrong).status_code == 409
    answer = _send(app, submit["send"], {**submit["data"], "confirm_email": lea.email})
    assert answer["signedOut"] is True
    assert answer["message"].startswith("Your account has been deleted.")
    assert app.get(_address(SETTINGS)).status_code == 401


def test_a_deletion_that_fails_can_be_tried_again(lea, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("storage")

    monkeypatch.setattr("crush_lu.views_account.delete_full_account", fail)
    app = _app(lea)
    sent = {"deletion_type": "full_account", "confirm_email": lea.email}
    refused = _post(app, DATA, sent)
    assert (refused.status_code, refused.json()["message"]) == (
        409,
        "An error occurred. Please try again.",
    )
    assert _get(app, SETTINGS)["title"]


# --------------------------------------------------------------------------
# Who may still see what
# --------------------------------------------------------------------------


OPEN = {
    "user_deletion": {BANNED, DATA},
    "deletion_in_progress": {BANNED, DATA, DELETE},
    "admin_action": {BANNED},
}


@pytest.mark.parametrize("reason", sorted(OPEN))
def test_a_banned_account_finds_only_what_the_website_leaves_open(lea, reason):
    app = _ban(lea, reason)
    opened = set()
    for path in (SETTINGS, NOTIFICATIONS, DATA, DELETE, BANNED, SUPPORT, BLOCKED):
        screen = app.get(_address(path))
        page = app.get(path)
        assert (screen.status_code == 200) == (page.status_code == 200), path
        if screen.status_code == 200:
            opened.add(path)
        else:
            assert screen.json() == {"error": "banned", "path": BANNED}
    assert opened == OPEN[reason]
    # The rest of the app says where to go.
    assert app.get("/api/app/v1/home/").json()["path"] == BANNED


def test_without_consent_only_the_question_opens(lea):
    UserDataConsent.objects.filter(user=lea).delete()
    app = Client(HTTP_USER_AGENT=UA["android"])
    app.force_login(lea)
    refused = app.get("/api/app/v1/home/", headers={"Accept-Language": "de"})
    assert refused.status_code == 403
    assert refused.json()["path"] == CONSENT.replace("/en/", "/de/")
    assert _post(app, CONSENT, {"marketing_consent": True}).status_code == 409
    assert app.get("/api/app/v1/home/").status_code == 403

    answer = _send(app, CONSENT, {"crushlu_consent": True, "marketing_consent": True})
    assert answer["message"] == "Thank you for confirming your consent!"
    assert UserDataConsent.objects.get(user=lea).marketing_consent
    assert app.get("/api/app/v1/home/").status_code == 200


def test_the_answers_for_other_clients_stay_as_they_are(lea):
    app = _ban(lea, "admin_action")
    assert app.get("/api/notifications/").json() == {"error": "banned"}


# --------------------------------------------------------------------------
# Blocked members, the language, photos of linked accounts
# --------------------------------------------------------------------------


def test_unblocking_and_thinking_again(lea):
    max_ = _make_user(username="max")
    UserBlock.objects.create(blocker=lea, blocked=max_, reason="not_interested")
    app = _app(lea)
    [row] = _kind(_get(app, BLOCKED), "rows")[0]["items"]
    unblock = row["actions"][0]
    screen = _send(app, unblock["send"], unblock["data"])["screen"]
    assert not UserBlock.objects.exists()
    assert _kind(screen, "notice")
    screen = _tap(app, screen, "Undo")["screen"]
    assert UserBlock.objects.get().reason == "not_interested"
    assert not _kind(screen, "card")
    # An old button changes nothing.
    _send(app, BLOCKED, {"unblock": lea.pk})
    assert UserBlock.objects.count() == 1


def test_the_language_picked_in_the_app(lea):
    app = _app(lea)
    path = "/api/app/v1/language/"
    assert app.post(path, {"language": "de"}, "application/json").status_code == 200
    profile = CrushProfile.objects.get(user=lea)
    assert (profile.preferred_language, profile.language_explicitly_set) == ("de", True)
    assert app.post(path, {"language": "xx"}, "application/json").status_code == 400
    assert Client().post(path, {}, "application/json").status_code == 401


def test_a_photo_from_a_linked_account(lea, linked, monkeypatch):
    url = "https://lh3.googleusercontent.com/a/photo"
    SocialAccount.objects.filter(pk=linked.pk).update(extra_data={"picture": url})
    app = _app(lea)
    photos = app.get("/api/app/v1/id/photos/linked/").json()["photos"]
    assert [(p["accountId"], p["name"]) for p in photos] == [(linked.pk, "Google")]
    assert photos[0]["url"].startswith(url)

    taken = []

    def save(user, account, slot):
        taken.append((user, account, slot))
        return {"success": len(taken) == 1, "error": "No photo", "photo_url": "x"}

    monkeypatch.setattr("crush_lu.social_photos.download_and_save_social_photo", save)

    def take(slot, account):
        return app.post(
            f"/api/app/v1/id/photos/{slot}/import/",
            {"accountId": account},
            content_type="application/json",
        )

    assert take(2, linked.pk).json()["slot"] == 2
    assert taken == [(lea, linked, 2)]
    assert take(2, linked.pk).json() == {"code": "photo_refused", "message": "No photo"}
    assert take(2, linked.pk + 1).status_code == 409
    assert take(4, linked.pk).status_code == 404
    assert take(1, "x").status_code == 400
    assert len(taken) == 2


# --------------------------------------------------------------------------
# What the app's own tests run on
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(lea, linked):
    """See the test of the same name in ``test_member_app_screens.py``."""
    _phone(lea, "Pixel")
    app = _app(lea)
    screens = {}

    def keep(name, client, path, *sent):
        screens[name] = {
            "path": path,
            "screen": _get(client, path),
            "answers": [_post(client, path, data).json() for data in sent],
        }

    keep("settings", app, SETTINGS)
    keep("notifications", app, NOTIFICATIONS)
    keep("danger", app, DANGER)
    keep("support", app, SUPPORT)
    keep(
        "password",
        app,
        CHANGE_PASSWORD,
        {"oldpassword": "x", "password1": PHRASE[::-1]},
    )
    keep("data", app, DATA)
    app = _ban(lea, "user_deletion")
    keep("left", app, BANNED, {"crushlu_consent": False})
    everything = {"deletion_type": "full_account", "confirm_email": lea.email}
    screens["data"]["answers"] = [_post(app, DATA, everything).json()]

    file = APP_FIXTURES / "account.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
