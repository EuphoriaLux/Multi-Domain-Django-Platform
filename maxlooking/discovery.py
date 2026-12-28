"""Public search and share resources behind MaxLooking's existing host gate."""

from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.views.decorators.http import last_modified, require_safe

ORIGIN = "https://maxlooking.lu"
PREVIEW = Path(__file__).with_name("social-preview.png")
PAGES = {
    "home": {
        "title": "Compare profile photos privately · MaxLooking",
        "description": (
            "Compare two profile photos privately in your browser. Try portrait, "
            "square and circle crops, then download your favorite as a JPEG. "
            "No sign-up or upload."
        ),
    },
    "demo": {
        "title": "Try a profile photo comparison · MaxLooking",
        "description": (
            "Practice choosing a profile photo with sample portraits. See how "
            "expression, lighting and framing change a first impression."
        ),
    },
}


def live(request):
    return (
        getattr(settings, "DJANGO_ENV", None) == "production"
        and settings.MAXLOOKING_PRODUCTION_ENABLED
        and request.get_host().lower() == "maxlooking.lu"
    )


@require_safe
def robots(request):
    lines = ["User-agent: *", "Disallow: /"]
    if live(request):
        # Allow crawlers to read noindex on the editor, login and privacy pages.
        # Keep them out of the private gallery, moderation and member endpoints.
        lines = [
            "User-agent: *",
            "Allow: /",
            f"Disallow: {reverse('gallery')}",
            f"Disallow: {reverse('moderation')}",
            f"Disallow: {reverse('profile')}",
            f"Disallow: {reverse('consent')}",
            f"Disallow: {reverse('withdraw')}",
            f"Sitemap: {ORIGIN}{reverse('sitemap')}",
        ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain")


@require_safe
def sitemap(request):
    if not live(request):
        raise Http404
    entries = "".join(
        f"<url><loc>{ORIGIN}{reverse(name)}</loc></url>" for name in PAGES
    )
    return HttpResponse(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{entries}</urlset>",
        content_type="application/xml",
    )


@require_safe
@last_modified(
    lambda request: datetime.fromtimestamp(PREVIEW.stat().st_mtime, timezone.utc)
)
def social_preview(request):
    # This fixed asset must not resolve to a gallery upload or an arbitrary path.
    response = HttpResponse(PREVIEW.read_bytes(), content_type="image/png")
    # Session middleware can renew a member's cookie even for this fixed resource.
    scope = "private" if request.COOKIES else "public"
    response["Cache-Control"] = f"{scope}, max-age=3600"
    if not live(request):
        response["X-Robots-Tag"] = "noindex, nofollow"
    return response
