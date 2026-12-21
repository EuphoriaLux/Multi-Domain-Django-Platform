"""TestFlight sign-in and APNs are isolated from Android and the App Store."""

import base64
import re
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth.models import Group, User
from django.test import Client
from django.urls import reverse

from crush_lu import ios_push
from crush_lu.mobile_auth import handoff_url
from crush_lu.models import IOSAppDevice, IOSNativeAuthCode, PlaygroundAccount
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services import playground_sso as sso

pytestmark = pytest.mark.django_db

CALLBACK = "crushluiosstaging://auth"
ANDROID = "crushlustaging://auth"
TOPIC = "lu.crush.app.staging"
HANDOFF = "/api/mobile/ios/auth/handoff/"
CONFIG = "/api/mobile/ios/config/"
DEVICES = "/api/mobile/ios/devices/"
ACCOUNT = "/en/id/account/?sub=notifications"
UA = "CrushLUApp/1.0.2"
SESSION = b'<meta name="crush-ios-session" content="authenticated">'


@pytest.fixture(autouse=True)
def staging(settings):
    settings.DJANGO_ENV = "staging"
    settings.IOS_AUTH_REDIRECT_URIS = [CALLBACK]
    settings.ANDROID_AUTH_REDIRECT_URIS = [ANDROID]
    settings.IOS_APP_BUNDLE_ID = TOPIC
    # Deliberately leave old credentials and a sandbox flag on this slot.
    settings.IOS_APNS_BUNDLE_ID = "lu.crush.app"
    settings.IOS_APNS_USE_SANDBOX = True
    settings.IOS_APNS_TEAM_ID = "test-team"
    settings.IOS_APNS_KEY_ID = "store-key"
    settings.IOS_APNS_PRIVATE_KEY = "store-private"
    settings.IOS_TESTFLIGHT_APNS_KEY_ID = "staging-key"
    settings.IOS_TESTFLIGHT_APNS_PRIVATE_KEY_BASE64 = base64.b64encode(
        b"staging-private"
    ).decode()


def _member(username):
    user = User.objects.create_user(username=username, email=f"{username}@example.com")
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    return user


@pytest.fixture
def tester(client):
    user = _member("tester")
    user.groups.add(Group.objects.create(name="Crush iOS staging testers"))
    client.force_login(user)
    return user


def _complete(browser):
    response = browser.get(HANDOFF, {"redirect_uri": CALLBACK})
    callback = urlparse(response["Location"])
    assert callback.scheme == "crushluiosstaging"
    return parse_qs(callback.query)["complete_url"][0]


def _register(client, token="staging-token", **kwargs):
    return client.post(
        DEVICES + "register/",
        {
            "bundleId": TOPIC,
            "environment": "production",
            "deviceToken": token,
            **kwargs,
        },
        content_type="application/json",
    )


def test_staging_uses_only_the_testflight_key(client, settings):
    assert ios_push._get_apns_config() == {
        "bundle_id": TOPIC,
        "key_id": "staging-key",
        "private_key": "staging-private",
        "team_id": "test-team",
        "host": "https://api.push.apple.com",
    }
    features = client.get(CONFIG).json()["features"]
    assert features["nativePushEnabled"] and not features["universalLinksEnabled"]
    settings.IOS_TESTFLIGHT_APNS_KEY_ID = ""
    assert ios_push._get_apns_config() is None
    settings.IOS_TESTFLIGHT_APNS_KEY_ID = "staging-key"
    settings.IOS_TESTFLIGHT_APNS_PRIVATE_KEY_BASE64 = ""
    assert not client.get(CONFIG).json()["features"]["nativePushEnabled"]
    assert ios_push._get_apns_config() is None


def test_staging_webview_and_registration_recheck_membership(client, tester):
    app = Client(HTTP_USER_AGENT=UA)
    assert SESSION not in app.get("/en/login/").content
    assert client.get(HANDOFF, {"redirect_uri": "crushlu://auth"}).status_code == 400
    callback = _complete(client)
    tester.groups.clear()
    tester.groups.add(Group.objects.create(name="Crush Android staging testers"))
    assert app.get(callback).status_code == 403
    assert "_auth_user_id" not in app.session
    assert client.get(HANDOFF, {"redirect_uri": CALLBACK}).status_code == 403
    assert client.get(ACCOUNT + "&source=ios_app").status_code == 200
    assert client.get(ACCOUNT, HTTP_USER_AGENT=UA).status_code == 403
    assert client.get(ACCOUNT, HTTP_X_CRUSH_CLIENT="ios-app").status_code == 403
    assert client.get(DEVICES).status_code == 403
    assert _register(client).status_code == 403
    assert not IOSAppDevice.objects.exists()

    tester.groups.add(Group.objects.get(name="Crush iOS staging testers"))
    callback = _complete(client)
    assert app.get(callback).status_code == 302
    assert SESSION in app.get(ACCOUNT).content
    assert _register(app).status_code == 200
    tester.groups.clear()
    assert app.get(callback).status_code == 403
    assert app.get(ACCOUNT).status_code == 403
    assert (
        client.post(
            DEVICES + "preferences/",
            {"newMessages": False},
            content_type="application/json",
        ).status_code
        == 403
    )
    logout = reverse("account_logout", urlconf="azureproject.urls_crush")
    assert app.post(logout).status_code == 302
    assert not IOSAppDevice.objects.get().enabled


def test_native_registration_uses_authenticated_page_csrf(client, tester):
    app = Client(
        enforce_csrf_checks=True, HTTP_HOST="test.crush.lu", HTTP_USER_AGENT=UA
    )
    assert app.get(_complete(client), secure=True).status_code == 302
    page = app.get(ACCOUNT, secure=True)
    assert SESSION in page.content
    csrf = re.search(rb'value="([^"]+)" id="csrf-token-input"', page.content)
    assert csrf
    payload = {
        "deviceToken": "acbd" * 16,
        "bundleId": TOPIC,
        "environment": "production",
    }
    headers = {"HTTP_ORIGIN": "https://test.crush.lu", "HTTP_X_CRUSH_CLIENT": "ios-app"}

    def post():
        return app.post(
            DEVICES + "register/",
            payload,
            secure=True,
            content_type="application/json",
            **headers,
        )

    assert post().status_code == 403
    headers["HTTP_X_CSRFTOKEN"] = csrf[1].decode()
    assert post().status_code == 200
    assert IOSAppDevice.objects.get().user == tester


@pytest.mark.parametrize(
    "endpoint,callback",
    [("ios", ANDROID), ("android", CALLBACK), ("ios", "crushlu://auth")],
)
def test_shared_code_table_cannot_cross_apps(tester, endpoint, callback):
    tester.groups.add(Group.objects.create(name="Crush Android staging testers"))
    code = IOSNativeAuthCode.issue(tester, callback)
    app = Client()
    response = app.get(
        f"/api/mobile/{endpoint}/auth/complete/{code}/", {"redirect_uri": CALLBACK}
    )
    assert response.status_code == 403
    assert "_auth_user_id" not in app.session


def test_sso_resumes_only_the_pending_testflight_handoff(
    client, tester, settings, monkeypatch
):
    settings.COACH_PLAYGROUND_SSO_SECRET = "s" * 48
    settings.COACH_PLAYGROUND_SSO_ISSUER = "https://crush.lu"
    monkeypatch.setenv("DJANGO_ENV", "staging")
    PlaygroundAccount.objects.create(
        user=tester, kind="coach", production_account_id=111
    )
    browser = Client(HTTP_HOST="test.crush.lu")
    target = handoff_url("ios", CALLBACK)
    login = browser.get(f"{HANDOFF}?redirect_uri={CALLBACK}")
    assert urlparse(login.url).path == "/en/login/"
    assert parse_qs(urlparse(login.url).query)["next"] == [target]
    for path in (handoff_url("android", ANDROID), target + "&extra=1", target):
        start = browser.get("/coach-playground/sso/start/", {"next": path})
        assert start.status_code == 302
        assert browser.session[sso.PENDING_SESSION_KEY]["next"] == (
            target if path == target else "/en/coach/playground/"
        )

    original = int(time.time()) - 3600
    session = client.session
    session[sso.SIGNED_IN_AT_SESSION_KEY] = original
    session.save()
    app = Client(HTTP_USER_AGENT=UA)
    callback = _complete(client)
    assert app.get(callback).status_code == 302
    assert app.get(callback).status_code == 302
    assert app.session[sso.SIGNED_IN_AT_SESSION_KEY] == original
    assert _register(app).status_code == 200
    code = IOSNativeAuthCode.issue(tester, CALLBACK)
    assert Client().get(f"/api/mobile/ios/auth/complete/{code}/").status_code == 400
    assert Client().get(callback).status_code == 400
    with patch.object(sso, "FRESHNESS_SECONDS", 300):
        assert app.get(ACCOUNT).url == "/en/login/"
        assert "_auth_user_id" not in app.session


def test_staging_apns_routes_only_current_tester_and_topic(client, tester):
    legacy = IOSAppDevice.objects.create(user=tester, device_token="app-store-token")
    development = IOSAppDevice.objects.create(
        user=tester,
        device_token="development-token",
        bundle_id=TOPIC,
        environment="sandbox",
    )
    assert _register(client, bundleId="lu.crush.app").status_code == 403
    assert _register(client, environment="sandbox").status_code == 403
    assert _register(client, token=legacy.device_token).status_code == 400
    assert _register(client, token=development.device_token).status_code == 400
    assert _register(client).status_code == 200
    assert len(client.get(DEVICES).json()["devices"]) == 1
    device = IOSAppDevice.objects.get(device_token="staging-token")
    with (
        patch("crush_lu.ios_push._build_apns_jwt", return_value="test"),
        patch("crush_lu.ios_push.httpx.Client") as transport,
    ):
        post = transport.return_value.__enter__.return_value.post
        post.return_value.status_code = 200
        assert not ios_push.send_ios_push_to_device(legacy, "title", "body")
        result = ios_push.send_native_push_notification(tester, "title", "body")
        assert result["total"] == result["success"] == 1
        assert (
            post.call_args.args[0]
            == "https://api.push.apple.com/3/device/staging-token"
        )
        assert post.call_args.kwargs["headers"]["apns-topic"] == TOPIC
        tester.groups.clear()
        assert (
            ios_push.send_native_push_notification(tester, "title", "body")["total"]
            == 0
        )
        assert not ios_push.send_ios_push_to_device(device, "title", "body")
        post.assert_called_once()


def test_session_switch_and_token_rotation_revoke_only_owned_registrations(
    client, tester
):
    app = Client(HTTP_USER_AGENT=UA)
    assert app.get(_complete(client)).status_code == 302
    assert _register(app, "old-token").status_code == 200
    assert _register(app, "active-token").status_code == 200
    assert not IOSAppDevice.objects.get(device_token="old-token").enabled
    other = _member("other")
    other.groups.add(Group.objects.get(name="Crush iOS staging testers"))
    client.force_login(other)
    assert app.get(_complete(client)).status_code == 302
    assert not IOSAppDevice.objects.get(device_token="active-token").enabled
    assert _register(app, "active-token").status_code == 200
    moved = IOSAppDevice.objects.get(device_token="active-token")
    assert moved.user == other and moved.enabled
    client.force_login(tester)
    assert _register(client, "active-token").status_code == 200
    app.logout()
    moved.refresh_from_db()
    assert moved.user == tester and moved.enabled
    client.logout()
    moved.refresh_from_db()
    assert not moved.enabled


def test_production_ignores_testflight_credentials_and_devices(
    client, tester, settings
):
    settings.DJANGO_ENV = "production"
    settings.IOS_APP_BUNDLE_ID = "lu.crush.app"
    settings.IOS_AUTH_REDIRECT_URIS = ["crushlu://auth"]
    settings.IOS_APNS_USE_SANDBOX = False
    tester.groups.clear()
    assert ios_push._get_apns_config()["key_id"] == "store-key"
    assert client.get(HANDOFF, {"redirect_uri": CALLBACK}).status_code == 400
    assert client.get(HANDOFF, {"redirect_uri": "crushlu://auth"}).status_code == 302
    assert _register(client).status_code == 400
    assert _register(client, token="store", bundleId="lu.crush.app").status_code == 200
    staging_device = IOSAppDevice.objects.create(
        user=tester, device_token="private", bundle_id=TOPIC
    )
    assert not ios_push.send_ios_push_to_device(staging_device, "title", "body")
    assert ios_push.eligible_devices(tester.pk).get().device_token == "store"
    assert len(client.get(DEVICES).json()["devices"]) == 1
