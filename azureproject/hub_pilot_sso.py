"""Disabled-by-default issuer for the isolated Hub pilot. No production JWTs."""

import base64
import hashlib
import hmac
import json
import re
import secrets
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import path, reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

CALLBACK = "https://staging-hub.crush.lu/foundation/"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
PREFIX = "hub-pilot-v1:"


def enabled(request):
    secret = getattr(settings, "HUB_PILOT_EXCHANGE_KEY", "")
    if (
        not getattr(settings, "HUB_PILOT_ISSUER", False)
        or settings.DEBUG
        or not request.is_secure()
        or request.get_host() != "crush.lu"
        or len(secret) < 43
        or secret == settings.SECRET_KEY
    ):
        raise Http404
    return secret


def eligible(user):
    return (
        user.is_active
        and user.is_staff
        and str(user.pk) in settings.HUB_PILOT_STAFF_IDS
    )


@never_cache
@require_GET
def authorize(request):
    enabled(request)
    state = request.GET.get("state", "")
    challenge = request.GET.get("challenge", "")
    if (
        not TOKEN.fullmatch(state)
        or not TOKEN.fullmatch(challenge)
        or set(request.GET) != {"state", "challenge"}
    ):
        return HttpResponse(status=400)
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path(), reverse("account_login"))
    if not eligible(request.user):
        return HttpResponse("Pilot access is restricted.", status=403)
    code = secrets.token_urlsafe(32)
    if not cache.add(PREFIX + code, (request.user.pk, state, challenge), timeout=60):
        return HttpResponse(status=503)
    response = HttpResponseRedirect(
        CALLBACK + "#" + urlencode({"code": code, "state": state})
    )
    response["Referrer-Policy"] = "no-referrer"
    return response


@csrf_exempt
@never_cache
@require_POST
def exchange(request):
    secret = enabled(request)
    if request.content_type != "application/json" or not hmac.compare_digest(
        request.headers.get("Authorization", "").encode(), ("Bearer " + secret).encode()
    ):
        return HttpResponse(status=401)
    try:
        data = json.loads(request.body)
        code, verifier, state = (data[k] for k in ("code", "verifier", "state"))
        if not all(TOKEN.fullmatch(v) for v in (code, verifier, state)):
            return HttpResponse(status=400)
    except (ValueError, TypeError, KeyError):
        return HttpResponse(status=400)
    key = PREFIX + code
    saved = cache.get(key)
    if not saved or not cache.add(key + ":spent", True, timeout=60):
        return HttpResponse(status=401)
    cache.delete(key)
    pk, expected, challenge = saved
    proof = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    if not hmac.compare_digest(proof, challenge) or not hmac.compare_digest(
        state, expected
    ):
        return HttpResponse(status=401)
    user = get_user_model().objects.filter(pk=pk).first()
    if not user or not eligible(user):
        return HttpResponse(status=403)
    return JsonResponse(
        {"sub": str(pk), "state": state, "aud": "hub-pilot", "iss": "https://crush.lu"}
    )


urlpatterns = [path("authorize/", authorize), path("exchange/", exchange)]
