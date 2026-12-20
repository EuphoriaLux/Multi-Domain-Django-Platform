"""Staging Android tester access across browser handoff, WebView and FCM."""

import json
import os
import subprocess
import sys
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth.models import Group, User
from django.test import Client
from django.urls import reverse

from crush_lu.android_push import send_native_android_push_notification
from crush_lu.models import AndroidAppDevice, IOSNativeAuthCode
from crush_lu.models.profiles import UserDataConsent

pytestmark = pytest.mark.django_db

CALLBACK = "crushlustaging://auth"
PACKAGE = "lu.crush.app.staging"
HANDOFF = "/api/mobile/android/auth/handoff/"
REGISTER = "/api/mobile/android/devices/register/"
ACCOUNT = "/en/id/account/?sub=notifications"
ANDROID = "CrushLUAndroid/1.0.6-staging"


@pytest.fixture(autouse=True)
def staging(settings):
    settings.DJANGO_ENV = "staging"
    settings.ANDROID_AUTH_REDIRECT_URIS = [CALLBACK]
    settings.ANDROID_APP_PACKAGE = PACKAGE


@pytest.fixture
def member(client):
    user = User.objects.create_user(username="app-member", email="member@example.com")
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    client.force_login(user)
    return user


@pytest.fixture
def testers():
    return Group.objects.create(name="Crush Android staging testers")


@pytest.mark.parametrize("slot", ["staging", "production"])
def test_slot_android_app_links_and_callback(client, settings, slot):
    # Import the real slot settings in isolation. Production installs process-
    # wide logging and host validation hooks that must not leak into pytest.
    script = """
import json
from azureproject import production as cfg
print(json.dumps({key: getattr(cfg, key) for key in (
    "DJANGO_ENV", "ANDROID_APP_PACKAGE", "ANDROID_APP_NAME", "ANDROID_PLAY_STORE_URL",
    "ANDROID_AUTH_REDIRECT_URIS", "ANDROID_APP_SHA256_CERT_FINGERPRINTS",
)}))
"""
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP") if k in os.environ}
    output = subprocess.check_output(
        [sys.executable, "-c", script],
        env={
            **env,
            "DJANGO_ENV": slot,
            "SECRET_KEY": "android-slot-settings-test",
            "WEBSITE_HOSTNAME": "android-slot.test",
            "POSTGRESQLCONNSTR_pythonappConnection": (
                "dbname=test host=localhost user=test password=test"
            ),
            "ANDROID_APP_SHA256_CERT_FINGERPRINTS": "AA:BB",
            "ANDROID_PLAY_STORE_URL": "https://play.google.com/store/apps/",
        },
        text=True,
        timeout=60,
    )
    for key, value in json.loads(output.splitlines()[-1]).items():
        setattr(settings, key, value)
    links = client.get("/.well-known/assetlinks.json").json()
    app = client.get("/api/mobile/android/config/").json()["app"]
    if slot == "staging":
        assert links[0]["target"]["site"] == "https://test.crush.lu"
        assert settings.ANDROID_AUTH_REDIRECT_URIS == [CALLBACK]
        assert app["name"] == "Crush (Staging)"
        assert app["playStoreUrl"] == ""
        fingerprint = (
            bytes.fromhex(
                "86ba49d8e765bee4bc6f78cc8510733b139df375d526dad4b8f4d1157304de9e"
            )
            .hex(":")
            .upper()
        )
    else:
        assert links[0]["target"]["site"] == "https://crush.lu"
        assert settings.ANDROID_AUTH_REDIRECT_URIS == ["crushlu://auth"]
        assert app["playStoreUrl"] == "https://play.google.com/store/apps/"
        fingerprint = "AA:BB"
    assert app["packageName"] == (PACKAGE if slot == "staging" else "lu.crush.app")
    assert links[1]["target"] == {
        "namespace": "android_app",
        "package_name": app["packageName"],
        "sha256_cert_fingerprints": [fingerprint],
    }


def test_staging_handoff_is_restricted_without_changing_browser_login(client, member):
    member.is_staff = member.is_superuser = True
    member.save()
    assert client.get(HANDOFF, {"redirect_uri": "crushlu://auth"}).status_code == 400
    assert client.get(HANDOFF, {"redirect_uri": CALLBACK}).status_code == 403
    assert not IOSNativeAuthCode.objects.exists()
    assert client.session["_auth_user_id"] == str(member.pk)
    assert client.get(ACCOUNT + "&source=android_app").status_code == 200
    assert client.get(ACCOUNT, HTTP_USER_AGENT="CrushLUApp/1.0").status_code == 200
    assert client.get(ACCOUNT, HTTP_USER_AGENT=ANDROID).status_code == 403
    assert client.get(ACCOUNT, HTTP_X_CRUSH_CLIENT="android-app").status_code == 403


def test_staging_handoff_rechecks_membership_on_completion_and_replay(
    client, member, testers
):
    def issue():
        response = client.get(HANDOFF, {"redirect_uri": CALLBACK})
        assert response.status_code == 302
        callback = urlparse(response["Location"])
        assert callback.scheme == "crushlustaging"
        return urlparse(parse_qs(callback.query)["complete_url"][0]).path

    app = Client()
    member.groups.add(testers)
    path = issue()
    member.groups.remove(testers)
    assert app.get(path).status_code == 403
    assert "_auth_user_id" not in app.session

    member.groups.add(testers)
    path = issue()
    assert app.get(path).status_code == 302
    assert app.get(path).status_code == 302
    assert app.get(ACCOUNT).status_code == 200
    member.groups.remove(testers)
    assert app.get(path).status_code == 403
    blocked = app.get(ACCOUNT, HTTP_ACCEPT="text/html")
    assert blocked.status_code == 403
    logout = reverse("account_logout", urlconf="azureproject.urls_crush")
    assert f'href="{logout}"' in blocked.content.decode()
    assert app.get(logout).status_code == 200
    assert app.post(logout).status_code == 302
    assert "_auth_user_id" not in app.session


def test_staging_completion_checks_issued_callback_and_active_user(member, testers):
    app = Client()
    member.groups.add(testers)
    code = IOSNativeAuthCode.issue(member, "crushlu://auth")
    url = f"/api/mobile/android/auth/complete/{code}/"
    assert app.get(url, {"redirect_uri": CALLBACK}).status_code == 403
    member.is_active = False
    member.save(update_fields=["is_active"])
    code = IOSNativeAuthCode.issue(member, CALLBACK)
    assert app.get(f"/api/mobile/android/auth/complete/{code}/").status_code == 403
    assert "_auth_user_id" not in app.session


def test_staging_ios_sign_in_does_not_require_android_membership(member):
    ios = Client(HTTP_USER_AGENT="CrushLUApp/1.0")
    code = IOSNativeAuthCode.issue(member, "crushlu://auth")
    assert ios.get(f"/api/mobile/ios/auth/complete/{code}/").status_code == 302
    assert ios.session["crush_ios_app"] is True
    assert ios.get(ACCOUNT).status_code == 200


def test_registration_and_delivery_require_tester_and_staging_package(
    client, member, testers
):
    def register(package):
        return client.post(
            REGISTER,
            {"registrationToken": "staging-token", "packageName": package},
            content_type="application/json",
        )

    assert register(PACKAGE).status_code == 403
    member.groups.add(testers)
    assert register("lu.crush.app").status_code == 403
    assert not AndroidAppDevice.objects.exists()
    assert register(PACKAGE).status_code == 200
    AndroidAppDevice.objects.create(user=member, registration_token="legacy-token")

    with (
        patch("crush_lu.android_push._get_fcm_access_token", return_value=("t", "p")),
        patch("crush_lu.android_push.requests.post") as post,
    ):
        post.return_value.status_code = 200
        assert send_native_android_push_notification(member, "T", "B")["total"] == 1
        assert post.call_args.kwargs["json"]["message"]["token"] == "staging-token"
        member.groups.remove(testers)
        assert send_native_android_push_notification(member, "T", "B")["total"] == 0
        post.assert_called_once()


def test_production_session_unaffected(client, member, settings):
    settings.DJANGO_ENV = "production"
    settings.ANDROID_APP_PACKAGE = "lu.crush.app"
    settings.ANDROID_AUTH_REDIRECT_URIS = ["crushlu://auth"]
    assert client.get(ACCOUNT, HTTP_USER_AGENT=ANDROID).status_code == 200
    assert client.get(HANDOFF, {"redirect_uri": "crushlu://auth"}).status_code == 302
