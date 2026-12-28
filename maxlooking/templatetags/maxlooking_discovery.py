from django import template
from django.urls import reverse

from maxlooking.discovery import ORIGIN, PAGES, live

register = template.Library()


@register.simple_tag
def public_page(request):
    # Use a fixed origin and named paths. Never publish query strings or user data.
    name = request.resolver_match.url_name
    if name not in PAGES or request.user.is_authenticated:
        return None
    return {
        **PAGES[name],
        "home": name == "home",
        "canonical": ORIGIN + reverse(name),
        "image": ORIGIN + reverse("social_preview"),
        "indexable": live(request),
    }
