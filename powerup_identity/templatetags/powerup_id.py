from django import template

from powerup_identity.routing import current_portal

register = template.Library()


@register.simple_tag(takes_context=True)
def identity_url(context):
    request = context.get("request")
    portal = current_portal()
    if (
        portal
        and request
        and request.get_host().lower() in {portal.crush, portal.maxlooking}
        and request.user.is_authenticated
        and not request.user.is_staff
        and not request.user.is_superuser
    ):
        return f"https://{portal.host}/account/"
    return ""
