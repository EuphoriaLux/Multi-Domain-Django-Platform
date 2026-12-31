"""
Centralized domain configuration for multi-domain routing.

All domain-related settings should reference this file to maintain
a single source of truth for domain configuration.

Usage:
    from azureproject.domains import DOMAINS, DEV_DEFAULT, get_domain_config

To test a different site locally, change DEV_DEFAULT:
    DEV_DEFAULT = 'power-up.lu'  # or 'arborist.lu'
"""

DOMAINS = {
    "id.power-up.lu": {
        "urlconf": "powerup_identity.urls",
        "name": "Power-Up ID",
        "app": "powerup_identity",
        "aliases": [],
    },
    "test-id.power-up.lu": {
        "urlconf": "powerup_identity.urls",
        "name": "Power-Up ID",
        "app": "powerup_identity",
        "aliases": [],
    },
    "maxlooking.lu": {
        "urlconf": "azureproject.urls_maxlooking",
        "name": "MaxLooking",
        "app": "maxlooking",
        "aliases": ["www.maxlooking.lu", "test.maxlooking.lu"],
    },
    "arborist.lu": {
        "urlconf": "azureproject.urls_arborist",
        "name": "Arborist",
        "app": "arborist",
        "aliases": ["www.arborist.lu", "test.arborist.lu"],
    },
    "crush.lu": {
        "urlconf": "azureproject.urls_crush",
        "name": "Crush.lu",
        "app": "crush_lu",
        "aliases": ["www.crush.lu", "test.crush.lu"],
    },
    "api.crush.lu": {
        "urlconf": "azureproject.urls_api",
        "name": "Crush.lu API",
        "app": "hub",
        "aliases": ["test.api.crush.lu"],
    },
    "power-up.lu": {
        "urlconf": "azureproject.urls_power_up",
        "name": "Power-Up",
        "app": "power_up",
        "aliases": [
            "www.power-up.lu",
            "powerup.lu",
            "www.powerup.lu",
            "test.power-up.lu",
            "test.powerup.lu",
        ],
    },
    "portal.powerup.lu": {
        "urlconf": "azureproject.urls_portal",
        "name": "Power-Up Portal",
        "app": "power_up",
        "aliases": ["test-portal.powerup.lu"],
    },
}

# Development configuration
# Note: 'testserver' is added for pytest-django live_server fixture
DEV_HOSTS = ["localhost", "127.0.0.1", "192.168.178.184", "testserver", "10.0.2.2"]
DEV_DEFAULT = "crush.lu"  # Change this to test different sites locally

# Local development domain mappings (avoids HSTS issues with real domains)
DEV_DOMAIN_MAPPINGS = {
    "maxlooking.localhost": "maxlooking.lu",
    "arborist.localhost": "arborist.lu",
    "crush.localhost": "crush.lu",
    "power-up.localhost": "power-up.lu",
    "powerup.localhost": "power-up.lu",
    "portal.localhost": "portal.powerup.lu",
    "api.localhost": "api.crush.lu",
}

# Production fallback (used for unknown domains and Azure hostnames)
PRODUCTION_DEFAULT = "crush.lu"

# Domains that exist only to send visitors somewhere else. They are never
# routed to a urlconf and serve no content of their own -- the request is
# answered with a 301 by RedirectWWWToRootDomainMiddleware, long before
# DomainURLRoutingMiddleware would pick a urlconf.
#
# Keys are exact hostnames (list the www. name too if it has a DNS record);
# values are absolute URLs including the scheme.
#
# Every path lands on the target as given -- the request path is deliberately
# NOT carried over. A parked domain has no inbound deep links to preserve, and
# copying the path across would mostly manufacture 404s: the sites' user-facing
# routes live inside i18n_patterns(prefix_default_language=True), so a copied
# path only resolves if that exact page happens to exist on the target (see
# AGENTS.md). One fixed page per domain is the only reliably valid choice.
#
# Point targets at an unprefixed path on a real page (e.g. /solutions/, not
# /en/solutions/). The 301 is cached by browsers for good, so it should stay
# language-neutral; the target's LocaleMiddleware then sends each visitor to
# /en/, /de/ or /fr/ with an ordinary 302. Use the site's canonical host, not
# an alias.
#
# moonlightdating.lu is a parked name that lands on the Power-Up event
# solutions page (ticketing, quiz nights, speed dating for businesses).
#
# Note: the redirect middleware is only installed by azureproject.production,
# so these hosts do nothing under the dev settings module -- same as the
# existing www. redirects.
REDIRECT_DOMAINS = {
    "moonlightdating.lu": "https://power-up.lu/solutions/",
    "www.moonlightdating.lu": "https://power-up.lu/solutions/",
}

# Sites that moved to a domain outside this platform. Unlike REDIRECT_DOMAINS,
# the host keeps its DOMAINS entry and is still routed: the path prefixes in
# "keep" go on serving, and every other path is answered with a 301 to
# "target" by RedirectWWWToRootDomainMiddleware. As with REDIRECT_DOMAINS the
# request path is not carried over -- the new site has pages of its own.
#
# Keys are exact hostnames (list the www. name too, so it does not take two
# hops); a kept path on www. still gets the ordinary www. -> apex redirect.
# test.* hosts are never redirected, so staging keeps the whole site.
#
# arborist.lu now lives at treleidir.lu. Its admin stays, because that is where
# the existing bookings are read. /static/ is listed for its stylesheets and
# scripts: azureproject.asgi serves those before Django runs, so this only
# keeps a missing asset a 404 instead of a cached 301.
_ARBORIST_MOVED = {
    "target": "https://treleidir.lu/",
    "keep": ("/arborist-admin/", "/static/"),
}
MOVED_DOMAINS = {
    "arborist.lu": _ARBORIST_MOVED,
    "www.arborist.lu": _ARBORIST_MOVED,
}


# Names that used to belong to the CDN (Azure Front Door, dropped with the move
# to the new subscription on 31 December 2026). The site itself links straight
# to the blob storage, but emails, event listings and social posts sent before
# that still load their pictures from here. The path and query (which can hold
# a signature) are the same on both, so RedirectWWWToRootDomainMiddleware
# answers with a 302 to the same file in the storage account.
MEDIA_DOMAINS = ("cdn.crush.lu",)


def get_domain_config(host):
    """
    Get configuration for a domain, checking both primary domains and aliases.

    Args:
        host: The HTTP host (may include port)

    Returns:
        Domain config dict if found, None otherwise
    """
    host = host.split(":")[0].lower().rstrip(".")

    # Direct match
    if host in DOMAINS:
        return DOMAINS[host]

    # Check aliases (e.g., www.crush.lu)
    for domain, config in DOMAINS.items():
        if host in config.get("aliases", []):
            return config

    return None


def get_canonical_domain(host):
    """Return the DOMAINS key a host belongs to, or None.

    Resolves primary domains, production aliases (www.*) and the
    ``*.localhost`` dev aliases in DEV_DOMAIN_MAPPINGS, so callers that gate
    on "which site is this" do not have to compare raw hosts.
    """
    host = host.split(":")[0].lower().rstrip(".")
    if host in DOMAINS:
        return host
    for domain, config in DOMAINS.items():
        if host in config.get("aliases", []):
            return domain
    return DEV_DOMAIN_MAPPINGS.get(host)


def get_urlconf_for_host(host):
    """
    Get the URL configuration module for a given host.

    Args:
        host: The HTTP host (may include port)

    Returns:
        URL configuration module path string
    """
    host = host.split(":")[0].lower()

    # Try to get domain config
    config = get_domain_config(host)
    if config:
        return config["urlconf"]

    # Check dev domain mappings (e.g., crush.localhost -> crush.lu)
    if host in DEV_DOMAIN_MAPPINGS:
        mapped_domain = DEV_DOMAIN_MAPPINGS[host]
        return DOMAINS[mapped_domain]["urlconf"]

    # Development hosts
    if host in DEV_HOSTS:
        return DOMAINS[DEV_DEFAULT]["urlconf"]

    # Azure App Service hostname
    if host.endswith(".azurewebsites.net"):
        return DOMAINS[PRODUCTION_DEFAULT]["urlconf"]

    # Fallback to production default
    return DOMAINS[PRODUCTION_DEFAULT]["urlconf"]


def get_all_hosts():
    """
    Get all valid hosts for ALLOWED_HOSTS configuration.

    Returns:
        List of all domain names, aliases and redirect-only hosts
    """
    hosts = list(DOMAINS.keys())
    for config in DOMAINS.values():
        hosts.extend(config.get("aliases", []))
    hosts.extend(REDIRECT_DOMAINS)
    hosts.extend(MEDIA_DOMAINS)
    hosts.extend(DEV_HOSTS)
    # Add dev domain mappings (*.localhost)
    hosts.extend(DEV_DOMAIN_MAPPINGS.keys())
    return hosts


def is_valid_domain(host):
    """
    Check if a host is a valid configured domain.

    Args:
        host: The HTTP host to check

    Returns:
        True if the host is configured, False otherwise
    """
    return get_domain_config(host) is not None


def get_redirect_target(host):
    """
    Get the external redirect target for a redirect-only domain.

    Args:
        host: The HTTP host (may include port)

    Returns:
        Absolute target URL string, or None if the host serves its own content
    """
    host = host.split(":")[0].lower().rstrip(".")
    return REDIRECT_DOMAINS.get(host)


def get_moved_target(host, path):
    """
    Get the external redirect target for a request to a moved site.

    Args:
        host: The HTTP host (may include port)
        path: The request path

    Returns:
        Absolute target URL string, or None if the host has not moved or the
        path is one the old host keeps serving
    """
    host = host.split(":")[0].lower().rstrip(".")
    moved = MOVED_DOMAINS.get(host)
    if moved is None:
        return None
    for prefix in moved["keep"]:
        # The bare prefix too, so /arborist-admin reaches APPEND_SLASH.
        if path == prefix.rstrip("/") or path.startswith(prefix):
            return None
    return moved["target"]
