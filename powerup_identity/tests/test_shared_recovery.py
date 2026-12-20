"""Both products share an identity and email budget, without counting links twice."""

import re
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress
from django.core.cache import cache
from django.test import Client

from powerup_identity.routing import STAGING

RESET = "/accounts/password/reset/"
HOSTS = (STAGING.host, STAGING.maxlooking)


@pytest.fixture(autouse=True)
def isolate(settings):
    settings.DJANGO_ENV = "staging"
    settings.POWERUP_ID_DASHBOARD_ENABLED = True
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "shared-recovery-tests",
        }
    }
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
@pytest.mark.parametrize("hosts", [HOSTS, HOSTS[::-1]])
def test_reset_through_both_products_from_same_network(
    hosts, django_user_model, mailoutbox
):
    user = django_user_model.objects.create_user("test", "member@example.org")
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    for index, host in enumerate(hosts):
        browser = Client(HTTP_HOST=host)
        mailoutbox.clear()
        start = browser.post(RESET, {"email": user.email}, secure=True)
        assert start.status_code == 302
        url = urlsplit(re.search(r"https?://\S+", mailoutbox[0].body)[0])
        assert url.hostname == host
        form_path = browser.get(url.path, secure=True).url
        password = f"distinct-new-recovery-password-{index}!"
        result = browser.post(
            form_path, {"password1": password, "password2": password}, secure=True
        )
        assert result.status_code == 302
        user.refresh_from_db()
        assert user.check_password(password)


@pytest.mark.django_db
def test_email_budget_remains_shared_and_completion_is_limited_separately():
    browsers = [Client(HTTP_HOST=host) for host in HOSTS]
    for i in range(3):
        browser = browsers[i % 2]
        assert browser.post(RESET, {}, secure=True).status_code != 429
        finish = browser.post(RESET + "key/1-set-password/", {}, secure=True)
        assert finish.status_code != 429
    for path in (RESET, RESET + "key/2-set-password/"):
        limited = browsers[1].post(path, {}, secure=True)
        assert limited.status_code == 429
        assert "Retry-After" in limited
    crush = Client(HTTP_HOST=STAGING.crush)
    assert crush.post(RESET, {}, secure=True).status_code == 429
