import json
import re
from io import BytesIO
from xml.etree import ElementTree

import pytest
from allauth.account.models import EmailAddress
from django.test import Client
from PIL import Image

from maxlooking.models import POLICY_VERSION, MaxLookingConsent

pytestmark = pytest.mark.django_db
ORIGIN = "https://maxlooking.lu"
PRIVATE = b'<meta name="robots" content="noindex, nofollow">'


@pytest.fixture
def live(settings):
    settings.DJANGO_ENV = "production"
    settings.MAXLOOKING_PRODUCTION_ENABLED = True
    return Client(HTTP_HOST="maxlooking.lu")


@pytest.mark.parametrize("path", ["/", "/demo/"])
def test_public_metadata_uses_only_canonical_path(live, path):
    response = live.get(path + "?next=/profile/&code=sample-token", secure=True)
    assert response.status_code == 200
    head = response.content.split(b"</head>")[0]
    assert PRIVATE not in head
    assert b"sample-token" not in head
    assert b'name="description" content="' in head
    assert f'<link rel="canonical" href="{ORIGIN}{path}">'.encode() in head
    assert f'property="og:url" content="{ORIGIN}{path}"'.encode() in head
    assert b'name="twitter:card" content="summary_large_image"' in head
    for prop in ("og:image", "twitter:image"):
        assert f'"{prop}" content="{ORIGIN}/social-preview.png"'.encode() in head
    assert b'property="og:image:width" content="1200"' in head
    assert b'property="og:image:height" content="630"' in head


def test_site_name_schema_and_csp(live):
    response = live.get("/", secure=True)
    match = re.search(
        r'<script type="application/ld\+json" nonce="([^"]+)">(.*?)</script>',
        response.content.decode(),
        re.DOTALL,
    )
    assert match
    assert f"'nonce-{match[1]}'" in response["Content-Security-Policy-Report-Only"]
    assert json.loads(match[2]) == {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": "MaxLooking",
        "url": ORIGIN + "/",
        "publisher": {
            "@type": "Organization",
            "name": "Power-Up",
            "url": "https://power-up.lu/",
        },
    }


@pytest.mark.parametrize(
    "path", ["/compare/", "/privacy/", "/accounts/login/", "/accounts/password/reset/"]
)
def test_private_pages_never_publish_cards(live, path):
    response = live.get(path, secure=True)
    assert response.status_code == 200
    head = response.content.split(b"</head>")[0]
    assert PRIVATE in head
    for tag in (b'property="og:', b'name="twitter:', b'rel="canonical"', b"ld+json"):
        assert tag not in head


def test_member_views_do_not_expose_membership_in_previews(live, django_user_model):
    user = django_user_model.objects.create_user("owner", email="owner@example.org")
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    MaxLookingConsent.objects.create(user=user, policy_version=POLICY_VERSION)
    live.force_login(user)
    for path in ("/profile/", "/photos/", "/demo/"):
        page = live.get(path, secure=True)
        assert page.status_code == 200
        head = page.content.split(b"</head>")[0]
        assert PRIVATE in head
        assert b'property="og:' not in head and b'name="twitter:' not in head
    card = live.get("/social-preview.png", secure=True)
    assert "private" in card["Cache-Control"]


def test_sitemap_lists_only_public_pages_and_robots_allows_noindex(live):
    rules = live.get("/robots.txt", secure=True)
    assert rules["Content-Type"] == "text/plain"
    lines = rules.content.decode().splitlines()
    assert "Allow: /" in lines and "Disallow: /" not in lines
    assert "Disallow: /photos/" in lines and "Disallow: /moderation/" in lines
    assert "Disallow: /compare/" not in lines
    assert f"Sitemap: {ORIGIN}/sitemap.xml" in lines
    response = live.get("/sitemap.xml", secure=True)
    assert response["Content-Type"] == "application/xml"
    root = ElementTree.fromstring(response.content)
    locations = root.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")
    assert [loc.text for loc in locations] == [ORIGIN + "/", ORIGIN + "/demo/"]


def test_fixed_share_card_dimensions_and_cache(live):
    card = live.get("/social-preview.png", secure=True)
    assert card.status_code == 200
    assert card["Content-Type"] == "image/png"
    assert "max-age=3600" in card["Cache-Control"]
    with Image.open(BytesIO(card.content)) as image:
        assert image.format == "PNG" and image.size == (1200, 630)
        image.verify()
    cached = live.get(
        "/social-preview.png", secure=True, HTTP_IF_MODIFIED_SINCE=card["Last-Modified"]
    )
    assert cached.status_code == 304


def test_compare_is_local_only(live):
    response = live.get("/compare/?sample=1", secure=True)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert "noindex" in response["X-Robots-Tag"]
    policy = response["Content-Security-Policy"]
    assert "connect-src 'none'" in policy
    assert "default-src 'none'" in policy
    assert "img-src 'self' blob:" in policy
    assert policy != live.get("/", secure=True).get("Content-Security-Policy")
    assert b"<form" not in response.content
    assert b"maxlooking/compare.js" in response.content
    assert live.post("/compare/", secure=True).status_code == 405


@pytest.mark.parametrize(
    "path", ["/robots.txt", "/sitemap.xml", "/social-preview.png", "/compare/"]
)
def test_whole_site_launch_gate_covers_search_assets(settings, path):
    settings.DJANGO_ENV = "production"
    settings.MAXLOOKING_PRODUCTION_ENABLED = False
    assert Client(HTTP_HOST="maxlooking.lu").get(path, secure=True).status_code == 404


@pytest.mark.parametrize(
    "environment, host",
    [("staging", "test.maxlooking.lu"), (None, "maxlooking.localhost:8000")],
)
def test_nonproduction_blocks_indexing(settings, environment, host):
    settings.DJANGO_ENV = environment
    settings.MAXLOOKING_PRODUCTION_ENABLED = True
    client = Client(HTTP_HOST=host)
    for path in ("/", "/demo/"):
        page = client.get(path, secure=True)
        assert PRIVATE in page.content
        assert b"application/ld+json" not in page.content
    assert client.get("/robots.txt", secure=True).content == (
        b"User-agent: *\nDisallow: /\n"
    )
    assert client.get("/sitemap.xml", secure=True).status_code == 404
    assert "noindex" in client.get("/social-preview.png", secure=True)["X-Robots-Tag"]
