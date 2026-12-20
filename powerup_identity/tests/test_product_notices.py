import pytest
from django.test import Client

from maxlooking.models import POLICY_VERSION, MaxLookingConsent
from powerup_identity.routing import PRODUCTION, STAGING

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "host,entry,expected",
    [
        (STAGING.host, "/accounts/login/", "verified primary email"),
        (STAGING.maxlooking, "/accounts/signup/", POLICY_VERSION),
    ],
)
def test_notice_before_sign_in(settings, host, entry, expected):
    settings.DJANGO_ENV = "staging"
    settings.POWERUP_ID_DASHBOARD_ENABLED = True
    client = Client(HTTP_HOST=host)
    assert b'href="/privacy/"' in client.get(entry, secure=True).content
    notice = client.get("/privacy/", secure=True)
    assert notice.status_code == 200
    assert expected.encode() in notice.content
    assert b"mailto:hello@power-up.lu" in notice.content
    assert b'name="agree"' not in notice.content
    assert not MaxLookingConsent.objects.exists()
    assert client.post("/privacy/", secure=True).status_code == 405


@pytest.mark.parametrize("host", [PRODUCTION.host, PRODUCTION.maxlooking])
def test_notice_respects_closed_product(settings, host):
    settings.DJANGO_ENV = "production"
    settings.POWERUP_ID_DASHBOARD_ENABLED = False
    settings.MAXLOOKING_PRODUCTION_ENABLED = False
    assert Client(HTTP_HOST=host).get("/privacy/", secure=True).status_code == 404
