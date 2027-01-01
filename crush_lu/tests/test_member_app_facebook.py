"""The Android app signs in with the token that the Facebook app gave it."""

from unittest.mock import patch

import pytest
import requests
from allauth.account.models import EmailAddress
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth.models import User
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client

from crush_lu.tests.test_member_app_api import API, UA, _member

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

SIGN_IN = f"{API}/auth/facebook/"
OUR_APP = "our-app"


class Facebook:
    """Stands in for graph.facebook.com."""

    def __init__(self):
        self.issued_to = OUR_APP
        self.valid = True
        self.down = False
        self.person = {"id": "fb-1", "email": "lea@example.com", "name": "Lea"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, params):
        if self.down:
            raise requests.ConnectionError
        if url.endswith("/debug_token"):
            assert params["input_token"] == "from-the-facebook-app"
            answer = {"data": {"is_valid": self.valid, "app_id": self.issued_to}}
        elif url.endswith("/oauth/access_token"):
            answer = {"access_token": "long-lived", "expires_in": 5_000_000}
        else:
            assert url.endswith("/me")
            answer = self.person
        response = requests.Response()
        response.status_code = 200
        response.json = lambda: answer
        return response


@pytest.fixture(autouse=True)
def facebook(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.FACEBOOK_CLIENT_TOKEN = "client-token"
    settings.ALLOWED_HOSTS = ["crush.lu"]
    app = SocialApp.objects.create(
        provider="facebook", name="Facebook", client_id=OUR_APP, secret="secret"
    )
    app.sites.set(Site.objects.all())
    stand_in = Facebook()
    with (
        patch.object(
            DefaultSocialAccountAdapter, "get_requests_session", lambda self: stand_in
        ),
        # The member's photo.
        patch("requests.get", side_effect=requests.ConnectionError),
    ):
        yield stand_in


@pytest.fixture
def member():
    user = _member("lea")
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    return user


@pytest.fixture
def linked(member):
    SocialAccount.objects.create(user=member, provider="facebook", uid="fb-1")
    return member


def _sign_in(app, **body):
    return app.post(
        SIGN_IN,
        body or {"accessToken": "from-the-facebook-app"},
        content_type="application/json",
    )


def _phone(platform):
    return Client(HTTP_HOST="crush.lu", HTTP_USER_AGENT=UA[platform])


@pytest.fixture
def app():
    return _phone("android")


def _signed_in(app):
    return app.session.get("_auth_user_id")


def test_a_linked_member_is_signed_in_for_as_long_as_after_the_browser(
    app, linked, settings
):
    response = _sign_in(app)

    assert response.status_code == 200
    assert set(response.json()) == {"member"}
    assert _signed_in(app) == str(linked.pk)
    assert app.session.get_expiry_age() == settings.MEMBER_APP_SESSION_AGE
    assert app.session["crush_android_app"] is True
    assert "oauth_provider" not in app.session
    assert "csrftoken" in response.cookies
    assert app.get(f"{API}/home/").status_code == 200


def test_the_same_address_finds_the_member_and_links_facebook(app, member):
    """As on the website."""
    assert _sign_in(app).status_code == 200
    assert _signed_in(app) == str(member.pk)
    assert SocialAccount.objects.get(uid="fb-1").user == member


def test_somebody_new_joins_in_the_browser(app, member, facebook):
    """They have to see the terms, and nothing is kept until then."""
    facebook.person = {"id": "fb-2", "email": "new@example.com", "name": "New"}
    response = _sign_in(app)

    assert response.status_code == 409
    assert response.json() == {"code": "use_browser"}
    assert _signed_in(app) is None
    assert User.objects.count() == 1
    assert not SocialAccount.objects.exists()


def test_an_address_that_nobody_confirmed_is_confirmed_in_the_browser(app, linked):
    EmailAddress.objects.filter(user=linked).update(verified=False)
    response = _sign_in(app)
    assert response.status_code == 409
    assert _signed_in(app) is None


def test_a_closed_account_stays_closed(app, linked):
    User.objects.filter(pk=linked.pk).update(is_active=False)
    assert _sign_in(app).status_code == 409
    assert _signed_in(app) is None


@pytest.mark.parametrize(
    "broken", [{"issued_to": "another-app"}, {"valid": False}, {"down": True}]
)
def test_facebook_has_to_vouch_for_the_token(app, linked, facebook, broken):
    """Any app on Facebook can get a token of a member who uses it."""
    vars(facebook).update(broken)
    response = _sign_in(app)
    assert response.status_code == 400
    assert response.json() == {"code": "refused"}
    assert _signed_in(app) is None


def test_another_member_takes_over(app, linked):
    app.force_login(_member("max"))
    assert _sign_in(app).status_code == 200
    assert _signed_in(app) == str(linked.pk)


@pytest.mark.parametrize("token", [None, "", 5, ["x"]])
def test_a_malformed_request_is_refused(app, linked, token):
    assert _sign_in(app, accessToken=token).status_code == 400


def test_a_form_of_another_website_is_refused(app, linked):
    response = app.post(SIGN_IN, {"accessToken": "from-the-facebook-app"})
    assert response.status_code == 400
    assert _signed_in(app) is None


def _config(app):
    return app.get(f"{API}/config/").json()["facebook"]


def test_the_android_app_learns_how_to_ask_the_facebook_app(app):
    assert _config(app) == {"appId": OUR_APP, "clientToken": "client-token"}


@pytest.mark.parametrize("why", ["no token", "no app", "staging", "iphone"])
def test_where_it_is_not_set_up_there_is_no_button_and_no_way_in(
    app, linked, settings, why
):
    if why == "no token":
        settings.FACEBOOK_CLIENT_TOKEN = ""
    elif why == "no app":
        SocialApp.objects.all().delete()
    elif why == "staging":
        settings.DJANGO_ENV = "staging"
    else:
        app = _phone("ios")
    assert _config(app) is None
    assert _sign_in(app).status_code == 404
    assert _signed_in(app) is None
