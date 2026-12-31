"""Facebook's sign-in page stays in the browser on Android.

The Facebook app owns facebook.com on Android and swallowed the page: the
member saw its feed and never came back to crush.lu (Tom, 2026-12-31).
"""

from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import requests
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers.facebook.views import FacebookOAuth2Adapter
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site

from crush_lu.tests.test_mobile_auth_handoff_chain import crush_client as crush_client

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

LOGIN = "/accounts/facebook/login/"
FACEBOOK = "www.facebook.com"
WEBKIT = "AppleWebKit/537.36 (KHTML, like Gecko)"
ANDROID = f"Mozilla/5.0 (Linux; Android 10; K) {WEBKIT}"
CHROME = f"{ANDROID} Chrome/159.0.0.0 Mobile Safari/537.36"
OTHERS = {
    "samsung": f"{ANDROID} SamsungBrowser/30.0 Chrome/144.0.0.0 Mobile Safari/537.36",
    "edge": f"{CHROME} EdgA/159.0.0.0",
    "firefox": "Mozilla/5.0 (Android 16; Mobile; rv:158.0) Gecko/158.0 Firefox/158.0",
    "app-view": (
        f"Mozilla/5.0 (Linux; Android 16; Pixel 8; wv) {WEBKIT} Version/4.0 "
        "Chrome/157.0.0.0 Mobile Safari/537.36"
    ),
    "facebook-app": f"{CHROME} [FB_IAB/FB4A;FBAV/534.0.0.7;]",
    "iphone": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/26.6 Mobile/15E148 Safari/604.1"
    ),
    "computer": (
        f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) {WEBKIT} "
        "Chrome/159.0.0.0 Safari/537.36"
    ),
    "none": "",
}


@pytest.fixture
def member(crush_client):
    user = get_user_model().objects.create_user("fb-member", "fb@example.com")
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    SocialAccount.objects.create(user=user, provider="facebook", uid="fb-1")
    app = SocialApp.objects.create(
        provider="facebook", name="Facebook", client_id="test-id", secret="test"
    )
    app.sites.set(Site.objects.all())
    return user


def _facebook_page(location):
    """The page of Facebook that an ``intent:`` address opens in Chrome."""
    assert urlsplit(location)[:2] == ("intent", FACEBOOK)
    address, rest = location.split("#Intent;")
    parts = dict(p.split("=", 1) for p in rest.removesuffix(";end").split(";"))
    page = unquote(parts["S.browser_fallback_url"])
    assert parts["scheme"] == "https"
    assert page == address.replace("intent://", "https://", 1)
    # An app that owns facebook.com would open instead of the browser.
    assert parts["package"] == "lu.crush.app"
    return page


def _continue(client, url, agent):
    client.defaults["HTTP_USER_AGENT"] = agent
    assert client.get(url).status_code == 200
    response = client.post(url)
    assert response.status_code == 302
    return response["Location"]


def _come_back(client, page):
    token = {"access_token": "tok", "expires_in": 3600, "token_type": "Bearer"}

    def complete_login(self, request, app, token, **kwargs):
        data = {"id": "fb-1", "email": "fb@example.com", "name": "Fb Member"}
        return app.get_provider(request).sociallogin_from_response(request, data)

    with patch.object(
        FacebookOAuth2Adapter, "get_access_token_data", lambda *a, **k: dict(token)
    ), patch.object(FacebookOAuth2Adapter, "complete_login", complete_login), patch(
        "requests.get", side_effect=requests.ConnectionError  # the profile photo
    ):
        response = client.get(
            f"{LOGIN}callback/",
            {"state": parse_qs(urlsplit(page).query)["state"][0], "code": "c"},
        )
    while response.status_code == 302 and response["Location"].startswith("/"):
        response = client.get(response["Location"])
    return response


def _handoff(client, **query):
    query = {"redirect_uri": "crushlu://auth", **query}
    response = client.get("/api/mobile/android/auth/handoff/", query)
    next_url = parse_qs(urlsplit(response["Location"]).query)["next"][0]
    return client.get(LOGIN, {"next": next_url}).request["QUERY_STRING"]


def test_android_chrome_opens_facebooks_page_itself(crush_client, member):
    page = _facebook_page(_continue(crush_client, LOGIN, CHROME))
    query = parse_qs(urlsplit(page).query)
    assert urlsplit(page)[:2] == ("https", FACEBOOK)
    assert query["client_id"] == ["test-id"]
    assert query["redirect_uri"][0].endswith(f"crush.lu{LOGIN}callback/")


@pytest.mark.parametrize("agent", OTHERS.values(), ids=OTHERS)
def test_other_browsers_are_redirected_as_before(crush_client, member, agent):
    location = _continue(crush_client, LOGIN, agent)
    assert urlsplit(location)[:2] == ("https", FACEBOOK)


@pytest.mark.parametrize(
    "query", [{"code_challenge": "a" * 43}, {}], ids=["flutter", "old-app"]
)
def test_page_with_a_button_leads_back_to_the_app(crush_client, member, query):
    url = f"{LOGIN}?{_handoff(crush_client, **query)}"
    page = _facebook_page(_continue(crush_client, url, CHROME))
    response = _come_back(crush_client, page)
    assert response.status_code == 200
    app_url = response.context["app_url"]
    assert app_url.startswith("crushlu://auth?code=")
    assert ("complete_url" in app_url) is not bool(query)
    html = response.content.decode()
    assert f'href="{app_url.replace("&", "&amp;")}"' in html
    assert "Go back to the app" in html
    assert "no-store" in response["Cache-Control"]
    # Only once: opened again, the signed-in browser goes straight to the app.
    again = {"redirect_uri": "crushlu://auth", **query}
    response = crush_client.get("/api/mobile/android/auth/handoff/", again)
    assert response.status_code == 302


def test_other_browsers_go_straight_back_to_the_app(crush_client, member):
    url = f"{LOGIN}?{_handoff(crush_client, code_challenge='a' * 43)}"
    page = _continue(crush_client, url, OTHERS["samsung"])
    response = _come_back(crush_client, page)
    assert response.status_code == 302
    assert response["Location"].startswith("crushlu://auth?code=")
