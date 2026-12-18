"""Shared identity, with membership owned by each product. No login side effects."""

from enum import StrEnum

from allauth.account.models import EmailAddress
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import Exists

from azureproject.domains import DOMAINS, get_canonical_domain


class Platform(StrEnum):
    CRUSH = "crush.lu"
    MAXLOOKING = "maxlooking.lu"


def enabled():
    # A non-sticky flag must never activate the pilot on a slot swap.
    return (
        getattr(settings, "DJANGO_ENV", None) == "staging"
        and settings.POWERUP_IDENTITY_ENABLED
    )


def current_periods(user_id):
    """Reusable MaxLooking policy query, including for the aggregate audit."""
    from maxlooking.models import POLICY_VERSION, MaxLookingConsent

    return MaxLookingConsent.objects.filter(
        user_id=user_id, policy_version=POLICY_VERSION, withdrawn_at__isnull=True
    )


def maxlooking_membership(user):
    if not user.is_authenticated or not user.is_active or not user.pk:
        return None
    verified = EmailAddress.objects.filter(user_id=user.pk, verified=True)
    return current_periods(user.pk).filter(Exists(verified)).first()


def has_membership(user, platform):
    """Internal eligibility only. Product permissions and ownership still apply."""
    if platform == Platform.MAXLOOKING:
        return maxlooking_membership(user) is not None
    if (
        platform == Platform.CRUSH
        and user.is_authenticated
        and user.is_active
        and user.pk
    ):
        from crush_lu.models.profiles import UserDataConsent

        return UserDataConsent.objects.filter(
            user_id=user.pk, crushlu_consent_given=True, crushlu_banned=False
        ).exists()
    return False


def current_platform(request):
    """Only serve the platform selected by both hostname and Django routing."""
    host = get_canonical_domain(request.get_host())
    for platform in Platform:
        if (
            host == platform
            and getattr(request, "urlconf", None) == DOMAINS[platform]["urlconf"]
        ):
            return platform
    raise PermissionDenied


def leave_current_platform(request, expected):
    """Called after the product's own confirmation, CSRF and authentication checks.

    No account target or deletion scope can be supplied by the browser. Do not
    require current consent here: a blocked member may need to retry erasure.
    """
    user = request.user
    if (
        not enabled()
        or request.method != "POST"
        or not user.is_authenticated
        or not user.is_active
    ):
        raise PermissionDenied
    platform = current_platform(request)
    if platform != expected:
        raise PermissionDenied
    if platform == Platform.MAXLOOKING:
        from maxlooking.views import change_membership

        change_membership(user, join=False)
    elif platform == Platform.CRUSH:
        from crush_lu.views_account import delete_crushlu_profile_only

        delete_crushlu_profile_only(user)
    else:
        raise PermissionDenied
