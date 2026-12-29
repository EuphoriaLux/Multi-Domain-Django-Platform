"""Existing links only. Product signup, account linking and PWA recovery stay separate."""

import logging

from allauth.account.internal.flows.login import record_authentication
from allauth.account.utils import perform_login
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers.apple.views import apple_post_callback
from allauth.socialaccount.providers.base import AuthProcess, ProviderException
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from django.conf import settings
from django.contrib import messages
from django.contrib.sites.shortcuts import get_current_site
from django.core.exceptions import (
    ImproperlyConfigured,
    MultipleObjectsReturned,
    ObjectDoesNotExist,
    PermissionDenied,
    ValidationError,
)
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from requests import RequestException

from azureproject.facebook_deletion import AmbiguousApplication, belongs_to_app

from .access import VIEW_PROVIDERS, privileged, verified, viewer
from .routing import portal_for_request
from .views import METHODS, mark_entry

PROVIDERS = {**METHODS, "luxid": "LuxID"}
logger = logging.getLogger(__name__)


# Provider libraries can include tokens in exception messages. Log only the type.
PROVIDER_ERRORS = (
    AmbiguousApplication,
    ImmediateHttpResponse,
    ImproperlyConfigured,
    KeyError,
    MultipleObjectsReturned,
    OAuth2Error,
    ObjectDoesNotExist,
    PermissionDenied,
    ProviderException,
    RequestException,
    ValidationError,
    ValueError,
    TypeError,
)


def usable(app, key):
    if not isinstance(app.settings, dict):
        return False
    if not app.pk or app.provider != key or app.provider_id not in ("", key):
        return False
    if not (app.client_id.strip() and app.secret.strip()):
        return False
    if key == "apple":
        return bool(
            app.key.strip() and str(app.settings.get("certificate_key") or "").strip()
        )
    if key == "luxid":
        return (
            str(app.settings.get("server_url", "")).rstrip("/")
            == "https://login-uat.luxid.lu"
            and app.settings.get("uid_field", "sub") == "sub"
            and not app.settings.get("openid_configuration_overrides")
        )
    return True


def configured(request):
    portal = portal_for_request(request)
    enabled = settings.POWERUP_ID_SOCIAL_PROVIDERS
    site = getattr(request, "site", None)
    if (
        not enabled
        or not site
        or not portal
        or site.domain.lower() != portal.host
        or get_current_site(request).pk != site.pk
    ):
        return {}
    apps = get_adapter(request).list_apps(request)
    result = {}
    for key in PROVIDERS:
        # The LuxID pilot client is UAT-only.
        if key not in enabled or (key == "luxid" and not portal.staging):
            continue
        matches = [
            app
            for app in apps
            if key in (app.provider, app.provider_id)
            and not (isinstance(app.settings, dict) and app.settings.get("hidden"))
        ]
        if len(matches) == 1 and usable(matches[0], key):
            result[key] = matches[0]
    return result


def buttons(request):
    return [
        (key, PROVIDERS[key], reverse(f"{key}_login")) for key in configured(request)
    ]


def application(request, key):
    app = configured(request).get(key)
    if not app or request.user.is_authenticated or viewer(request):
        raise Http404
    return app


def binding(request, app):
    return {
        "host": request.identity_portal.host,
        "app": app.pk,
        "client": app.client_id,
        "provider": app.provider,
    }


def retry(request):
    messages.error(
        request,
        "Sign-in couldn’t be completed. Use a linked login method or reset your password.",
    )
    return redirect("account_login")


@require_POST
def start(request, key):
    app = application(request, key)
    try:
        return app.get_provider(request).redirect(
            request,
            process=AuthProcess.LOGIN,
            next_url=reverse("dashboard"),
            data=binding(request, app),
        )
    except PROVIDER_ERRORS as exc:
        logger.warning("Power-Up ID %s start failed (%s)", key, type(exc).__name__)
        return retry(request)


@csrf_exempt
@require_POST
def apple_post(request):
    # The cross-site form POST has no Lax session cookie. Only the subsequent
    # same-site finish request may consume state and authenticate a member.
    application(request, "apple")
    return apple_post_callback(request)


def valid_link(account, app):
    if app.provider != "facebook":
        return True
    try:
        return belongs_to_app(account, app)
    except AmbiguousApplication:
        return False


def linked_member(request, app):
    provider = app.get_provider(request)
    state_id = request.GET.get("state")
    if not state_id:
        return None
    state = provider.unstash_redirect_state(request, state_id)
    if (
        state.get("process") != AuthProcess.LOGIN
        or state.get("data") != binding(request, app)
        or "error" in request.GET
        or not request.GET.get("code")
    ):
        return None

    # Use allauth's code exchange and provider validation, but stop before
    # SocialLogin.lookup(), which can update tokens and match users by email.
    adapter = provider.get_oauth2_adapter(request)
    client = adapter.get_client(request, app)
    payload = adapter.get_access_token_data(
        request, app, client, pkce_code_verifier=state.get("pkce_code_verifier")
    )
    token = adapter.parse_token(payload)
    token.app = app
    identity = adapter.complete_login(request, app, token, response=payload).account
    if identity.provider != app.provider or not identity.uid:
        return None
    account = (
        SocialAccount.objects.select_related("user")
        .filter(provider=app.provider, uid=identity.uid)
        .first()
    )
    if not account or not verified(account.user):
        return None
    if privileged(account.user) and app.provider not in VIEW_PROVIDERS:
        return None
    if not valid_link(account, app):
        return None
    return account


@require_GET
def callback(request, key):
    app = application(request, key)
    try:
        account = linked_member(request, app)
    except PROVIDER_ERRORS as exc:
        logger.warning("Power-Up ID %s callback failed (%s)", key, type(exc).__name__)
        return retry(request)
    if not account:
        return retry(request)
    user = account.user
    request.identity_login_owner = user.pk
    request.identity_login_link = account
    request.identity_login_app = app
    record_authentication(request, user, "socialaccount", provider=key, uid=account.uid)
    response = perform_login(request, user, redirect_url=reverse("dashboard"))
    mark_entry(request, user)
    return response
