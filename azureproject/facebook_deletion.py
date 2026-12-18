"""Meta app-data requests. A provider signature never authorizes product erasure."""

import base64
import hmac
import json
import logging
import re
import secrets
import time

from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.core import signing
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_safe

from .domains import get_canonical_domain

logger = logging.getLogger(__name__)


class AmbiguousApplication(Exception):
    """Retry after the operator resolves missing app provenance."""


def _decode(value):
    return base64.b64decode(
        value + "=" * (-len(value) % 4), altchars=b"-_", validate=True
    )


def _verify(request):
    host = request.get_host().split(":")[0].lower().rstrip(".")
    site = getattr(request, "site", None)
    if (
        get_canonical_domain(host) not in {"crush.lu", "maxlooking.lu"}
        or not site
        or site.domain.lower() != host
    ):
        return None
    values = request.POST.getlist("signed_request")
    if len(values) != 1 or len(values[0]) > 16384:
        return None
    match = re.fullmatch(r"([\w-]{43}=?)\.([\w-]+={0,2})", values[0], re.ASCII)
    if not match:
        return None
    signature, payload = match.groups()
    apps = SocialApp.objects.filter(provider="facebook", sites=site)
    matches = [
        app
        for app in apps
        if app.secret
        and app.client_id
        and not app.settings.get("hidden")
        and hmac.compare_digest(
            hmac.digest(app.secret.encode(), payload.encode("ascii"), "sha256"),
            _decode(signature),
        )
    ]
    if len(matches) != 1:
        return None
    app = matches[0]
    try:
        data = json.loads(_decode(payload).decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("algorithm") != "HMAC-SHA256":
        return None
    if "app_id" in data and str(data["app_id"]) != app.client_id:
        return None
    uid = str(data.get("user_id", ""))
    issued = data.get("issued_at")
    if not re.fullmatch(r"[1-9][0-9]{0,31}", uid):
        return None
    now = int(time.time())
    if type(issued) is not int or not now - 86400 <= issued <= now:
        return None
    return app, uid, issued


def belongs_to_app(account, app):
    # allauth keys links by (provider, uid), not by OAuth client. Don't
    # infer which app owns a legacy link when more than one could match.
    app_ids = set(
        SocialToken.objects.filter(account=account).values_list("app_id", flat=True)
    )
    if app_ids and app.pk not in app_ids and None not in app_ids:
        return False
    if (app_ids and app_ids != {app.pk}) or (
        not app_ids
        and SocialApp.objects.filter(provider="facebook").exclude(pk=app.pk).exists()
    ):
        raise AmbiguousApplication
    return True


@transaction.atomic
def _remove_connection(app, uid, issued):
    account = (
        SocialAccount.objects.select_for_update()
        .filter(provider="facebook", uid=uid)
        .first()
    )
    if not account or int(account.date_joined.timestamp()) > issued:
        return
    if not belongs_to_app(account, app):
        return
    # Cascades tokens and invokes the existing provider photo cache cleanup.
    account.delete()


def _signer(request):
    return signing.TimestampSigner(
        salt="facebook.disconnected." + request.get_host().lower()
    )


@csrf_exempt
@sensitive_post_parameters("signed_request")
@never_cache
@require_POST
def callback(request):
    verified = _verify(request)
    if not verified:
        return JsonResponse({"error": "Invalid signed request"}, status=400)
    try:
        _remove_connection(*verified)
    except Exception:  # noqa: BLE001 - storage backends raise different errors
        # Keep payloads, database errors and provider IDs out of logs.
        logger.error("Facebook connection cleanup needs retry or app assignment review")
        return JsonResponse({"error": "Cleanup unavailable"}, status=503)
    code = _signer(request).sign(secrets.token_hex(16))
    return JsonResponse(
        {
            "url": request.build_absolute_uri("/data-deletion/status/?code=" + code),
            "confirmation_code": code,
        }
    )


@never_cache
@require_safe
def status(request):
    try:
        _signer(request).unsign(request.GET.get("code", ""), max_age=30 * 86400)
    except signing.BadSignature as exc:
        raise Http404 from exc
    return render(request, "crush_lu/data_deletion_status.html")
