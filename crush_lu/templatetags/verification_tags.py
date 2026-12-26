from django import template
from crush_lu.services.verification_funnel import funnel_visible, member_funnel

register = template.Library()


@register.simple_tag(takes_context=True)
def verification_funnel(context):
    request = context["request"]
    if not request.user.is_authenticated or not funnel_visible(request.user):
        return None
    if not hasattr(request, "_verification_funnel"):
        request._verification_funnel = member_funnel(request.user)
    if (
        request.resolver_match
        and request.resolver_match.url_name in ("crush_connect_hub", "api_app_connect")
        and request._verification_funnel["state"] in ("ready", "paused")
    ):
        return None
    return request._verification_funnel


@register.simple_tag
def verification_checks_for(profile):
    """``{key: bool}`` of the four private checks, for the owner or a coach.

    Never use it on a surface another member sees: it reveals remote checks
    the public badge deliberately hides (visibility flags).
    """
    from crush_lu.services.public_verification import verification_checks

    if profile is None or not getattr(profile, "pk", None):
        return None
    cache = getattr(profile, "_verification_checks_cache", None)
    if cache is None:
        cache = verification_checks(profile)
        profile._verification_checks_cache = cache
    return cache


@register.simple_tag
def verification_details_for(profile):
    """Rows for ``components/verification_overview.html`` (coaches, owner)."""
    from crush_lu.services.public_verification import verification_details

    if profile is None or not getattr(profile, "pk", None):
        return []
    return verification_details(profile)
