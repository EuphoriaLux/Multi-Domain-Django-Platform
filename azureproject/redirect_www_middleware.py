# azureproject/redirect_www_middleware.py
"""
Middleware for handling domain redirects and Azure internal IPs.

This module handles:
- WWW to non-WWW redirects (www.crush.lu -> crush.lu)
- Azure hostname redirects (*.azurewebsites.net -> powerup.lu)
- Azure internal IP handling for health checks
- Staging subdomain (test.*) noindex headers
"""

from django.conf import settings
from django.http import HttpResponsePermanentRedirect, HttpResponseRedirect

from .domains import (
    DOMAINS,
    MEDIA_DOMAINS,
    PRODUCTION_DEFAULT,
    get_moved_target,
    get_redirect_target,
)


def is_staging_subdomain(host):
    """Check staging naming conventions (test.* and test-*)."""
    return host.startswith(("test.", "test-"))


class StagingNoIndexMiddleware:
    """
    Add X-Robots-Tag: noindex header for staging subdomains (test.* and test-*).

    This prevents search engines from indexing staging/test environments.
    The test.* subdomains point to the Azure staging slot for pre-production testing.

    Production's first application middleware rejects unconfigured hosts
    before this middleware can return or modify a response.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        host = request.get_host().split(":")[0].lower().rstrip(".")

        # Add noindex header for staging subdomains
        if is_staging_subdomain(host):
            response["X-Robots-Tag"] = "noindex, nofollow"

        return response


class AzureInternalIPMiddleware:
    """
    Middleware to handle Azure internal IPs (169.254.*) and localhost.

    Note: Host validation is now handled by custom_validate_host() in production.py
    to support OpenTelemetry middleware that runs before custom middleware.
    This middleware is kept for backwards compatibility.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Host validation now handled by custom_validate_host() monkey-patch
        return self.get_response(request)


class RedirectWWWToRootDomainMiddleware:
    """
    Redirect WWW subdomains to root domains and Azure hostnames to production domain.

    Redirects:
    - moonlightdating.lu -> power-up.lu/solutions/ (REDIRECT_DOMAINS, redirect-only domains)
    - arborist.lu -> treleidir.lu, except its admin (MOVED_DOMAINS, sites that moved away)
    - cdn.crush.lu -> the same file in the blob storage (MEDIA_DOMAINS, former CDN names)
    - www.crush.lu -> crush.lu
    - www.power-up.lu -> power-up.lu
    - *.azurewebsites.net -> crush.lu (PRODUCTION_DEFAULT)

    All redirects are HTTP 301 (permanent) for SEO purposes, except the ones to
    the blob storage: a CDN can come back, so those are HTTP 302.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Skip redirects for health check endpoints
        if request.path in ["/healthz/", "/healthz", "/readyz/", "/readyz"]:
            return self.get_response(request)

        # Use the same validated effective host as routing and CSRF checks.
        host = request.get_host().split(":")[0].lower().rstrip(".")

        if not host:
            return self.get_response(request)

        # Skip redirects for Azure internal IPs (health checks, monitoring)
        if host.startswith("169.254.") or host == "localhost":
            return self.get_response(request)

        # Skip redirects for staging subdomains (test.*)
        # These should stay on the staging slot, not redirect to production
        if is_staging_subdomain(host):
            return self.get_response(request)

        # Redirect-only domains never reach a urlconf: they are parked names
        # whose whole job is to hand the visitor to another site. The path is
        # not carried over -- see REDIRECT_DOMAINS in domains.py.
        target = get_redirect_target(host)
        if target:
            return HttpResponsePermanentRedirect(target)

        # A site that moved off the platform hands every visitor to its new
        # domain, apart from the paths it keeps serving -- see MOVED_DOMAINS.
        target = get_moved_target(host, request.path)
        if target:
            return HttpResponsePermanentRedirect(target)

        # Pictures in old emails and posts still point to the former CDN name.
        if host in MEDIA_DOMAINS:
            storage = f"https://{settings.AZURE_ACCOUNT_NAME}.blob.core.windows.net"
            response = HttpResponseRedirect(f"{storage}{request.get_full_path()}")
            response["Cache-Control"] = "public, max-age=86400"
            return response

        # Redirect Azure App Service hostname to production default
        if host.endswith(".azurewebsites.net"):
            new_url = f"https://{PRODUCTION_DEFAULT}{request.get_full_path()}"
            return HttpResponsePermanentRedirect(new_url)

        # Redirect www. to non-www version (only for configured domains)
        if host.startswith("www."):
            root_domain = host[4:]  # Remove 'www.'
            if root_domain in DOMAINS:
                new_url = f"https://{root_domain}{request.get_full_path()}"
                return HttpResponsePermanentRedirect(new_url)

        return self.get_response(request)
