"""Site assignment is an explicit configuration step, never a login side effect."""

import pytest
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialApp
from django.contrib.sites.models import Site

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "domains",
    [
        (),
        ("crush.lu",),
        ("test-id.power-up.lu", "test.maxlooking.lu"),
        ("id.power-up.lu", "maxlooking.lu"),
    ],
)
def test_apple_client_requires_explicit_site_assignment(settings, rf, domains):
    settings.SITE_ID = None
    app = SocialApp.objects.create(provider="apple", client_id="shared", secret="test")
    for domain in domains:
        site, _ = Site.objects.get_or_create(domain=domain, defaults={"name": domain})
        app.sites.add(site)

    host = "test.vinsdelux.com"
    settings.ALLOWED_HOSTS = [host]
    other, _ = Site.objects.get_or_create(domain=host, defaults={"name": host})
    request = rf.get("/", HTTP_HOST=host, secure=True)
    request.site = other
    adapter = get_adapter(request)

    def listed_apple_clients():
        return [p.app.pk for p in adapter.list_providers(request) if p.id == "apple"]

    assert listed_apple_clients() == []
    with pytest.raises(SocialApp.DoesNotExist):
        adapter.get_app(request, provider="apple")
    assert set(app.sites.values_list("domain", flat=True)) == set(domains)

    # An explicitly assigned product client must still work on the same host.
    own = SocialApp.objects.create(provider="apple", client_id="own", secret="test")
    own.sites.add(other)
    assert listed_apple_clients() == [own.pk]
    assert adapter.get_app(request, provider="apple").pk == own.pk
    assert set(app.sites.values_list("domain", flat=True)) == set(domains)
