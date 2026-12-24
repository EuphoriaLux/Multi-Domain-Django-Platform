"""Private codes in page addresses never reach GA4, Meta or App Insights."""

import uuid

import pytest
from django.contrib.auth.models import AnonymousUser
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import resolve

from azureproject.private_urls import redacted_url

TOKEN = str(uuid.UUID(int=7))
CRUSH = "azureproject.urls_crush"
CONFIRM = "/accounts/confirm-email/MTIz:1vXyZa:s3cr3t-sig_nature/"
RESET = "/accounts/password/reset/key/"


def _request(url):
    request = RequestFactory().get(url, headers={"host": "crush.lu"})
    request.user = AnonymousUser()
    request.urlconf = CRUSH
    request.resolver_match = resolve(request.path, urlconf=CRUSH)
    return request


@pytest.fixture(autouse=True)
def crush_urls(settings):
    settings.ROOT_URLCONF = CRUSH
    settings.ALLOWED_HOSTS = ["*"]


@pytest.mark.parametrize(
    "url, expected",
    [
        (CONFIRM, "/accounts/confirm-email/redacted/"),
        (f"{RESET}4f-d2abc-9f8e7d/", f"{RESET}redacted/"),
        (f"/en/unsubscribe/{TOKEN}/", "/en/unsubscribe/redacted/"),
        (f"/en/invite/{TOKEN}/", "/en/invite/redacted/"),
        (f"/en/book/{TOKEN}/", "/en/book/redacted/"),
        ("/en/journey/gift/GIFT-ABC123/", "/en/journey/gift/redacted/"),
        ("/payments/sumup/widget/abc-123/", "/payments/sumup/widget/redacted/"),
        (
            "/accounts/google/login/callback/?state=s1&code=c1&utm_source=x",
            "/accounts/google/login/callback/"
            "?state=redacted&code=redacted&utm_source=x",
        ),
        (f"/en/login/?next=/en/invite/{TOKEN}/", "/en/login/?next=redacted"),
    ],
)
def test_private_code_is_redacted(url, expected):
    assert redacted_url(_request(url)) == f"http://crush.lu{expected}"


@pytest.mark.parametrize(
    "url", ["/en/events/", "/en/login/?next=/en/events/", "/en/?utm_source=x&gclid=abc"]
)
def test_ordinary_address_is_untouched(url):
    assert redacted_url(_request(url)) is None


def _render(url):
    tags = "{% analytics_head %}{% analytics_body %}{% appinsights_head %}"
    return Template("{% load analytics %}" + tags).render(
        Context(
            {
                "request": _request(url),
                "GOOGLE_ANALYTICS_GTAG_PROPERTY_ID": "G-TEST",
                "FACEBOOK_PIXEL_ID": "123",
                "APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=x",
            }
        )
    )


@pytest.mark.django_db
def test_private_page_sends_only_the_redacted_address():
    html = _render(CONFIRM)
    location = "'page_location': \"http://crush.lu/accounts/confirm-email/redacted/\""
    assert "s3cr3t" not in html
    assert html.index(location) < html.index("gtag('config'")
    assert "fbevents.js" not in html
    assert "js.monitor.azure.com" not in html


@pytest.mark.django_db
def test_ordinary_page_keeps_all_trackers():
    html = _render("/en/events/")
    assert "page_location" not in html
    assert "fbevents.js" in html
    assert "js.monitor.azure.com" in html


@pytest.mark.django_db
def test_referrer_policy(client):
    private = client.get(CONFIRM, headers={"host": "crush.lu"})
    assert private.headers["Referrer-Policy"] == "strict-origin"
    ordinary = client.get("/en/login/", headers={"host": "crush.lu"})
    assert ordinary.headers.get("Referrer-Policy") != "strict-origin"
