"""The store app takes the web app's place (Tom, 2026-12-29).

Nobody is asked to install the web app any more: a phone is pointed to the app
in its store, and only where there is one. ``test_store_app_offer_js.py`` and
``test_prompt_queue_playwright.py`` cover what the browser decides.
"""

from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth.models import User

from crush_lu.models import AndroidAppDevice, IOSAppDevice, PushSubscription
from crush_lu.notification_service import NotificationService, NotificationType
from crush_lu.store_app import PLAY_STORE_URL
from crush_lu.tests.test_prompt_queue import ANDROID, _make_eligible_member

pytestmark = pytest.mark.django_db

APP_STORE_URL = "https://apps.apple.com/lu/app/crush-lu/id1234567890"
SAFARI_TAG = '<meta name="apple-itunes-app" content="app-id=1234567890">'
ANDROID_UA = ANDROID["HTTP_USER_AGENT"]
IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
COMPUTER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/143.0.0.0"


@pytest.fixture
def page(client, settings):
    """The events page for a member who may be offered the app."""
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, "crush.lu"]
    settings.IOS_APP_STORE_URL = ""
    user = _make_eligible_member("store-app@example.com")
    client.force_login(user)

    def get(user_agent, path="/en/events/"):
        response = client.get(path, HTTP_HOST="crush.lu", HTTP_USER_AGENT=user_agent)
        assert response.status_code == 200
        return response.content.decode()

    get.user = user
    return get


@pytest.mark.parametrize(
    "user_agent, app_store_url, offered",
    [
        (ANDROID_UA, "", PLAY_STORE_URL),
        (IPHONE_UA, "", None),
        (IPHONE_UA, APP_STORE_URL, APP_STORE_URL),
        (COMPUTER_UA, APP_STORE_URL, None),
        (f"{ANDROID_UA} CrushLUAndroid/1.0.6", "", None),
        (f"{ANDROID_UA} CrushLUAndroid/2.0.0 CrushMember/2.0.0", "", None),
        (f"{IPHONE_UA} CrushLUApp/1.0.2", APP_STORE_URL, None),
    ],
)
def test_each_phone_gets_its_own_store(
    page, settings, user_agent, app_store_url, offered
):
    settings.IOS_APP_STORE_URL = app_store_url
    html = page(user_agent)
    assert ('id="store-app-banner"' in html) == bool(offered)
    if offered:
        assert f'id="store-app-link" href="{offered}"' in html


def test_safari_offers_the_app_once_apple_has_it(page, settings, client):
    assert "apple-itunes-app" not in page(IPHONE_UA)
    settings.IOS_APP_STORE_URL = APP_STORE_URL
    assert SAFARI_TAG in page(IPHONE_UA)
    assert "apple-itunes-app" not in page(f"{IPHONE_UA} CrushLUApp/1.0.2")
    # Safari's own offer is small, so signed-out visitors get it as well.
    client.logout()
    assert SAFARI_TAG in page(IPHONE_UA)


@pytest.mark.parametrize(
    "model, user_agent", [(AndroidAppDevice, ANDROID_UA), (IOSAppDevice, IPHONE_UA)]
)
def test_member_who_has_the_app(page, settings, model, user_agent):
    settings.IOS_APP_STORE_URL = APP_STORE_URL
    token = "device_token" if model is IOSAppDevice else "registration_token"
    device = model.objects.create(user=page.user, **{token: "ab" * 32})
    html = page(user_agent)
    assert "data-has-store-app" in html
    assert "You already have the Crush.lu app" in html
    assert 'id="store-app-link"' not in html

    device.enabled = False
    device.save()
    html = page(user_agent)
    assert "data-has-store-app" not in html
    assert 'id="store-app-link"' in html


@pytest.mark.parametrize(
    "language, texts",
    [
        ("de", ["Crush.lu gibt es jetzt bei Google Play", "App holen"]),
        ("fr", ["Crush.lu est maintenant sur Google Play", "Installer l'app"]),
    ],
)
def test_offer_is_translated(page, language, texts):
    html = page(ANDROID_UA, f"/{language}/events/").replace("&#x27;", "'")
    banner = html[html.index('id="store-app-banner"') :]
    for text in texts:
        assert text in banner
    assert "Get the" not in banner[: banner.index('id="store-app-dismiss"')]


def test_no_page_offers_the_web_app_any_more(page):
    for path in ("/en/events/", "/en/dashboard/"):
        html = page(ANDROID_UA, path)
        for leftover in ("pwa-install", "pwaInstall", "Install App", "App installed"):
            assert leftover not in html, (path, leftover)


# --- One alert per phone ----------------------------------------------------


@pytest.fixture
def alerts(settings):
    """Notify a member and return the endpoints that got a web push."""
    settings.VAPID_PRIVATE_KEY = settings.VAPID_PUBLIC_KEY = "key"
    settings.VAPID_ADMIN_EMAIL = "admin@crush.lu"
    user = User.objects.create_user("alerts@example.com", "alerts@example.com")
    for name, user_agent in (
        ("android", ANDROID_UA),
        ("iphone", IPHONE_UA),
        ("computer", COMPUTER_UA),
    ):
        PushSubscription.objects.create(
            user=user,
            endpoint=f"https://fcm.googleapis.com/fcm/send/{name}",
            p256dh_key="p",
            auth_key="a",
            user_agent=user_agent,
        )

    def notify(app_user_agent=None, status=200):
        if app_user_agent:
            AndroidAppDevice.objects.create(
                user=user, registration_token="fcm", user_agent=app_user_agent
            )
        with patch("crush_lu.email_helpers.can_send_email", return_value=False), patch(
            "crush_lu.android_push._get_fcm_access_token",
            return_value=("token", "project"),
        ), patch(
            "crush_lu.android_push.requests.post",
            return_value=MagicMock(status_code=status, text="", json=dict),
        ), patch(
            "crush_lu.push_notifications.webpush"
        ) as webpush:
            result = NotificationService.notify(
                user=user,
                notification_type=NotificationType.PROFILE_APPROVED,
                context={},
            )
        sent = {
            call.kwargs["subscription_info"]["endpoint"].rsplit("/", 1)[1]
            for call in webpush.call_args_list
        }
        return sent, result

    return notify


def test_flutter_app_replaces_the_web_alert_on_android(alerts):
    sent, result = alerts("CrushLUAndroid/2.0.0 CrushMember/2.0.0")
    assert sent == {"iphone", "computer"}
    assert result.push_success_count == 3
    # Nothing is left behind for the next notification of the same process.
    AndroidAppDevice.objects.all().delete()
    assert alerts()[0] == {"android", "iphone", "computer"}


@pytest.mark.parametrize(
    "app_user_agent, status",
    [
        (None, 200),
        # The older app registers even while its notifications are off.
        ("Mozilla/5.0 CrushLUAndroid/1.0.7", 200),
        # The alert did not reach the app.
        ("CrushLUAndroid/2.0.0 CrushMember/2.0.0", 500),
    ],
)
def test_web_alert_stays_unless_the_app_surely_got_it(alerts, app_user_agent, status):
    assert alerts(app_user_agent, status)[0] == {"android", "iphone", "computer"}
