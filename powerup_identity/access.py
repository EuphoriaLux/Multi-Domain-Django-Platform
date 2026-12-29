"""Portal-only access for the verified owner of a privileged account."""

import json
import time

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.http import Http404
from django.middleware.csrf import rotate_token
from django.shortcuts import redirect
from django.utils.crypto import constant_time_compare, salted_hmac

from crush_lu.models import PlaygroundAccount

from .routing import portal_for_request

VIEW_SESSION = "powerup_id_viewer"
LIFETIME = 900
VIEW_PROVIDERS = {"google", "microsoft", "facebook"}


def verified(user):
    return (
        user.is_authenticated
        and user.is_active
        and not PlaygroundAccount.objects.filter(user=user).exists()
        and EmailAddress.objects.filter(
            user=user, primary=True, verified=True, email__iexact=user.email
        ).exists()
    )


def privileged(user):
    return user.is_staff or user.is_superuser


def eligible(user):
    """Only ordinary members may get a Django login, change data or recover."""
    return not privileged(user) and verified(user)


def _proof(portal, user, link, app, issued):
    # Never store the shared auth hash or the provider UID in a viewer session.
    data = [
        portal.host,
        user.pk,
        user.email,
        user.is_staff,
        user.is_superuser,
        user.get_session_auth_hash(),
        issued,
        [link.pk, link.provider, link.uid, app.pk, app.client_id] if link else None,
    ]
    return salted_hmac(
        "powerup_identity.viewer.v1", json.dumps(data), algorithm="sha256"
    ).hexdigest()


def start_view(request, user):
    """Only the account adapter calls this after allauth's login stages."""
    portal = portal_for_request(request)
    if (
        not portal
        or request.user.is_authenticated
        or getattr(request, "identity_login_owner", None) != user.pk
        or not privileged(user)
        or not verified(user)
    ):
        raise Http404
    link = getattr(request, "identity_login_link", None)
    app = getattr(request, "identity_login_app", None)
    if link and (
        link.user_id != user.pk
        or link.provider not in VIEW_PROVIDERS
        or not app
        or app.provider != link.provider
    ):
        raise Http404
    request.session.flush()
    rotate_token(request)
    issued = time.time()
    request.session[VIEW_SESSION] = {
        "owner": user.pk,
        "issued": issued,
        "link": link.pk if link else None,
        "proof": _proof(portal, user, link, app, issued),
    }
    request.session.set_expiry(LIFETIME)
    return redirect("dashboard")


def _owner(request, grant):
    if request.user.is_authenticated or not isinstance(grant, dict):
        return None
    issued = grant.get("issued")
    if (
        not isinstance(issued, (float, int))
        or not 0 <= time.time() - issued < LIFETIME
        or not isinstance(grant.get("owner"), int)
    ):
        return None
    user = get_user_model().objects.filter(pk=grant["owner"]).first()
    if not user or not privileged(user) or not verified(user):
        return None
    link = app = None
    if grant.get("link") is not None:
        from .social import configured, valid_link

        if not isinstance(grant["link"], int):
            return None
        link = SocialAccount.objects.filter(
            pk=grant["link"],
            user=user,
            provider__in=VIEW_PROVIDERS,
        ).first()
        if not link:
            return None
        app = configured(request).get(link.provider)
        if not app or not valid_link(link, app):
            return None
    if constant_time_compare(
        grant.get("proof", ""), _proof(request.identity_portal, user, link, app, issued)
    ):
        return user
    return None


def viewer(request):
    if VIEW_SESSION not in request.session:
        return None
    user = _owner(request, request.session[VIEW_SESSION])
    if not user:
        request.session.pop(VIEW_SESSION, None)
    return user
