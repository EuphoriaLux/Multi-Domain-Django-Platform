"""Keep LuxID phone verification separate from choosing a login account."""

from django.contrib.auth import get_user_model
from django.db.models import Q

from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers.base import AuthProcess

from crush_lu.models import CrushCoach, CrushProfile
from crush_lu.services.phone_ownership import canonical_phone, verified_elsewhere

_SUPPORTED_PREFIXES = ("+352", "+33", "+32", "+49", "+351")


def luxid_claims(extra_data):
    """Keep token-only claims when allauth also fetched UserInfo."""
    if not isinstance(extra_data, dict):
        return {}
    token = extra_data.get("id_token") or {}
    info = extra_data.get("userinfo") or {}
    return {**token, **info} or extra_data


def verified_luxid_phone(claims):
    """POST only releases verified numbers to Crush, so the flag is optional."""
    phone = claims.get("phone_number")
    if (
        isinstance(phone, str)
        and phone.startswith(_SUPPORTED_PREFIXES)
        and claims.get("phone_number_verified", True) is True
    ):
        return canonical_phone(phone)
    return ""


def conflicting_subject(request, account):
    """Run before allauth lookup can refresh another member's link and token."""
    state = getattr(request, "_luxid_connect_state", None)
    if state and (
        not request.user.is_authenticated
        or state.get("luxid_member_id") != request.user.pk
    ):
        return True
    extra = account.extra_data
    for source in (extra.get("id_token"), extra.get("userinfo")):
        if source and source.get("sub", account.uid) != account.uid:
            return True
    return (
        request.user.is_authenticated
        and SocialAccount.objects.filter(provider=account.provider, uid=account.uid)
        .exclude(user=request.user)
        .exists()
    )


def conflicting_account(request, sociallogin):
    """Check allauth's resolution before the profile sync and auto-approval signals."""
    connecting = sociallogin.state.get("process") == AuthProcess.CONNECT
    resolved = sociallogin.user
    if connecting and (
        not request.user.is_authenticated
        or (resolved.pk and resolved.pk != request.user.pk)
    ):
        return True

    # A returning subject already identifies its owner. Phone sync independently
    # skips a verified number held elsewhere, even if the provider now sends it.
    if sociallogin.account.pk:
        return False

    target = request.user if connecting else resolved
    claims = luxid_claims(sociallogin.account.extra_data)
    email = claims.get("email")
    # Staff email auto-login is deliberately suppressed. Check ownership even
    # when allauth returned an unsaved user or chose one of several matches.
    if email and (
        get_user_model()
        .objects.filter(
            Q(email__iexact=email)
            | Q(emailaddress__email__iexact=email, emailaddress__verified=True)
        )
        .exclude(pk=target.pk)
        .exists()
    ):
        return True

    phone = verified_luxid_phone(claims)
    if phone and verified_elsewhere(phone, exclude_user=target.pk):
        return True
    if not target.pk:
        return False

    # Never attach a replacement identity by matching just its contact details.
    native, oidc = CrushProfile.luxid_account_querysets(target.pk)
    if native.exists() or oidc.exists():
        return True
    if connecting:
        return False
    if (
        target.is_staff
        or target.is_superuser
        or CrushCoach.objects.filter(user=target).exists()
    ):
        return True

    # Updating an existing verified number requires an authenticated connect.
    if phone:
        previous = (
            CrushProfile.objects.filter(user=target, phone_verified=True)
            .values_list("phone_number", flat=True)
            .first()
        )
        if previous and canonical_phone(previous) != phone:
            return True
    return False
