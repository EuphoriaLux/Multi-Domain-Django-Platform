"""Keep private codes in URLs away from Google, Meta and browser telemetry.

Confirmation, password-reset, unsubscribe, gift and booking links carry their
code in the path, and social-login callbacks carry one in the query string.
Trackers send the full page address, and the next page's trackers send it
again as the referrer.
"""

from urllib.parse import parse_qsl, urlencode, urlsplit

from django.urls import Resolver404, resolve
from django.utils.encoding import iri_to_uri

REDACTED = "redacted"
PRIVATE_KWARGS = frozenset(
    {"key", "uidb36", "uidb64", "code", "gift_code", "checkout_id"}
)
PRIVATE_PARAMS = frozenset(
    {"code", "state", "token", "key", "id_token", "access_token", "am-ext-user-id"}
)


def _private_values(match):
    """Private route values; ``*token`` covers token routes added later."""
    kwargs = getattr(match, "kwargs", None) or {}
    return [
        str(value)
        for name, value in kwargs.items()
        if value and (name in PRIVATE_KWARGS or name.endswith("token"))
    ]


def _next_is_private(value):
    """True when a ``next`` target is itself a private link."""
    parts = urlsplit(value)
    if any(name in PRIVATE_PARAMS for name, _ in parse_qsl(parts.query)):
        return True
    try:
        return bool(_private_values(resolve(parts.path)))
    except Resolver404:
        return False


def redacted_url(request):
    """The page address without its private codes, or None if it has none."""
    values = _private_values(getattr(request, "resolver_match", None))
    path = request.path
    if values:
        # allauth's reset link joins two values in one segment: <uid>-<key>.
        private = {*values, "-".join(values)}
        path = "/".join(
            REDACTED if segment in private else segment for segment in path.split("/")
        )
    params, changed = [], path != request.path
    for name, value in parse_qsl(
        request.META.get("QUERY_STRING", ""), keep_blank_values=True
    ):
        if name in PRIVATE_PARAMS or (name == "next" and _next_is_private(value)):
            value, changed = REDACTED, True
        params.append((name, value))
    if not changed:
        return None
    query = f"?{urlencode(params)}" if params else ""
    return f"{request.scheme}://{request.get_host()}{iri_to_uri(path)}{query}"


class PrivateUrlReferrerMiddleware:
    """Send only the origin as referrer from pages with a private address.

    ``strict-origin``, not ``no-referrer``: the latter makes browsers post
    ``Origin: null``, which Django's CSRF check refuses, so the confirm and
    reset forms on these pages would stop working.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if redacted_url(request) is not None:
            response.headers.setdefault("Referrer-Policy", "strict-origin")
        return response
