from django import template
from django.conf import settings

register = template.Library()


@register.simple_tag(takes_context=True)
def identity_url(context):
    request = context.get("request")
    if (
        settings.POWERUP_ID_DASHBOARD_ENABLED
        and getattr(settings, "DJANGO_ENV", None) == "staging"
        and request
        and request.get_host() in {"test.crush.lu", "test.maxlooking.lu"}
        and request.user.is_authenticated
        and not request.user.is_staff
        and not request.user.is_superuser
    ):
        return "https://test-id.power-up.lu/account/"
    return ""
