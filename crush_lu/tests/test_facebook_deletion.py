import base64
import hmac
import json
import time
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client

from crush_lu.models import CrushProfile
from maxlooking.models import POLICY_VERSION, MaxLookingConsent, Photo

pytestmark = pytest.mark.django_db
PATH = "/facebook/data-deletion/"


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def signed(secret="fixture", **claims):
    payload = encode(
        json.dumps(
            {
                "user_id": "123",
                "issued_at": int(time.time()),
                "algorithm": "HMAC-SHA256",
                **claims,
            }
        ).encode()
    )
    sig = encode(hmac.digest(secret.encode(), payload, "sha256"))
    return {"signed_request": (sig + b"." + payload).decode()}


def application(domain, secret="fixture", client_id="12"):
    site, _ = Site.objects.get_or_create(domain=domain, defaults={"name": domain})
    app = SocialApp.objects.create(
        provider="facebook", name=domain, client_id=client_id, secret=secret
    )
    app.sites.add(site)
    return app


@pytest.fixture
def fb(settings, django_user_model, monkeypatch):
    settings.SITE_ID = None
    cache.clear()
    Site.objects.clear_cache()
    monkeypatch.setattr(
        "crush_lu.social_photos.delete_social_photo_cache", lambda account: None
    )
    user = django_user_model.objects.create_user(
        "member", email="member@example.org", password="existing"
    )
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    CrushProfile.objects.create(user=user)
    MaxLookingConsent.objects.create(user=user, policy_version=POLICY_VERSION)
    Photo.objects.create(owner=user)
    account = SocialAccount.objects.create(user=user, provider="facebook", uid="123")
    SocialAccount.objects.create(user=user, provider="google", uid="123")
    yield account
    cache.clear()
    Site.objects.clear_cache()


@pytest.mark.parametrize(
    "host,path",
    [("crush.lu", PATH), ("test.crush.lu", "/en" + PATH), ("test.maxlooking.lu", PATH)],
)
def test_scoped_cleanup(fb, host, path):
    app = application(host)
    SocialToken.objects.create(app=app, account=fb, token="test-token")
    application("unrelated.example", "other", "13")
    client = Client(HTTP_HOST=host, enforce_csrf_checks=True)
    body = signed()
    response = client.post(path, body, secure=True)
    assert response.status_code == 200
    assert not SocialAccount.objects.filter(pk=fb.pk).exists()
    assert not SocialToken.objects.exists()
    assert SocialAccount.objects.get(provider="google").user == fb.user
    fb.user.refresh_from_db()
    assert fb.user.is_active and fb.user.check_password("existing")
    assert EmailAddress.objects.get(user=fb.user).verified
    assert CrushProfile.objects.filter(user=fb.user).exists()
    assert MaxLookingConsent.objects.filter(user=fb.user).exists()
    assert Photo.objects.filter(owner=fb.user).exists()
    assert client.post(path, body).status_code == 200
    receipt = response.json()
    assert receipt["confirmation_code"] in receipt["url"]
    url = urlsplit(receipt["url"])
    assert url.hostname == host and url.scheme == "https"
    assert client.get(url.path + "?" + url.query).status_code == 200
    assert client.get(url.path + "?code=fake", follow=True).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"signed_request": "garbage"},
        signed("other"),
        signed(algorithm="none"),
        signed(user_id=""),
        signed(issued_at=0),
        signed(issued_at=None),
        signed(app_id="other"),
    ],
)
def test_invalid_proof(fb, body):
    application("crush.lu")
    client = Client(HTTP_HOST="crush.lu")
    assert client.post(PATH, body).status_code == 400
    assert SocialAccount.objects.filter(pk=fb.pk).exists()


def test_future_proof_is_rejected(fb):
    application("crush.lu")
    client = Client(HTTP_HOST="crush.lu")
    # Collection may precede this request by more than ten minutes in CI.
    body = signed(issued_at=int(time.time()) + 600)
    assert client.post(PATH, body).status_code == 400
    assert SocialAccount.objects.filter(pk=fb.pk).exists()


def test_different_app_same_uid_and_ambiguous_legacy(fb):
    application("crush.lu")
    other = application("maxlooking.lu", "other", "13")
    client = Client(HTTP_HOST="crush.lu")
    assert client.post(PATH, signed("other")).status_code == 400
    assert client.post(PATH, signed()).status_code == 503
    SocialToken.objects.create(app=other, account=fb, token="test")
    assert client.post(PATH, signed()).status_code == 200
    assert SocialAccount.objects.filter(pk=fb.pk).exists()
    assert SocialToken.objects.filter(account=fb).exists()


def test_relinked_after_request(fb):
    application("crush.lu")
    client = Client(HTTP_HOST="crush.lu")
    assert client.post(PATH, signed(issued_at=int(time.time()) - 10)).status_code == 200
    assert SocialAccount.objects.filter(pk=fb.pk).exists()


def test_cache_failure_retries(fb, monkeypatch):
    def fail(account):
        raise OSError

    application("crush.lu")
    client = Client(HTTP_HOST="crush.lu")
    monkeypatch.setattr("crush_lu.social_photos.delete_social_photo_cache", fail)
    assert client.post(PATH, signed()).status_code == 503
    assert SocialAccount.objects.filter(pk=fb.pk).exists()


def test_existing_crush_facebook_identity_is_bound_to_the_original_app(fb, rf):
    from allauth.core import context
    from allauth.core.exceptions import ImmediateHttpResponse
    from allauth.socialaccount.adapter import get_adapter
    from django.contrib.auth.models import AnonymousUser

    app = application("crush.lu")
    request = rf.get("/accounts/facebook/login/callback/", HTTP_HOST="crush.lu")
    request.user = AnonymousUser()
    request.site = app.sites.get()
    request.session = {}
    payload = {"id": "123", "name": "Member", "email": fb.user.email}
    with context.request_context(request):
        provider = get_adapter(request).get_provider(request, "facebook")
        login = provider.sociallogin_from_response(request, payload)
        login.lookup()
        assert login.user == fb.user
        other = application("test.maxlooking.lu", "other", "13")
        SocialToken.objects.create(app=app, account=fb, token="existing")
        provider.app = other
        with pytest.raises(ImmediateHttpResponse):
            provider.sociallogin_from_response(request, payload)
        assert SocialToken.objects.get(account=fb).token == "existing"
