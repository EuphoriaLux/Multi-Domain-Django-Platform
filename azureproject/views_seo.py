# azureproject/views_seo.py
"""
SEO-related views for all domains (Power-Up, Arborist).

This module provides domain-specific robots.txt generation.
Crush.lu has its own views_seo.py in the crush_lu app.
"""

from django.http import HttpResponse
from django.views.decorators.cache import cache_page
from django.views.decorators.http import require_GET


@require_GET
@cache_page(60 * 60 * 24)  # Cache for 24 hours
def robots_txt_powerup(request):
    """
    Generate robots.txt for PowerUP business networking platform.

    NOTE: powerup.lu now redirects to power-up.lu corporate site.
    This view is kept for backwards compatibility during transition.
    """
    # Redirect to power-up.lu robots.txt for consistency
    return robots_txt_power_up(request)


@require_GET
@cache_page(60 * 60 * 24)  # Cache for 24 hours
def robots_txt_power_up(request):
    """
    Generate robots.txt for Power-Up corporate/investor site.

    Simple static site - allow crawling of all public pages.
    No auth, no API, no forms - just static content.
    """
    lines = [
        "# Robots.txt for Power-Up Corporate Site",
        "# https://power-up.lu/robots.txt",
        "",
        "User-agent: *",
        "",
        "# Allow all public pages",
        "Allow: /",
        "",
        "# Block health check endpoint",
        "Disallow: /healthz/",
        "Disallow: /readyz/",
        "",
        "# Crawl delay (be nice to our server)",
        "Crawl-delay: 1",
        "",
        "# No sitemap yet - static corporate site",
        "",
    ]

    return HttpResponse("\n".join(lines), content_type="text/plain")


@require_GET
@cache_page(60 * 60 * 24)  # Cache for 24 hours
def robots_txt_arborist(request):
    """
    Generate robots.txt for Arborist informational site.

    Simple static site - allow crawling of all public pages.
    No auth, no API, no forms - just static content.
    """
    lines = [
        "# Robots.txt for Arborist",
        "# https://arborist.lu/robots.txt",
        "",
        "User-agent: *",
        "",
        "# Allow all public pages",
        "Allow: /",
        "",
        "# Block health check endpoint",
        "Disallow: /healthz/",
        "Disallow: /readyz/",
        "",
        "# Crawl delay (be nice to our server)",
        "Crawl-delay: 1",
        "",
        "# Sitemap location",
        "Sitemap: https://arborist.lu/sitemap.xml",
        "",
    ]

    return HttpResponse("\n".join(lines), content_type="text/plain")
