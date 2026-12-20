"""Explicit host pairs for the independently enabled account dashboard."""

from dataclasses import dataclass

from django.conf import settings


@dataclass(frozen=True)
class Portal:
    host: str
    crush: str
    maxlooking: str
    staging: bool

    @property
    def maxlooking_enabled(self):
        return self.staging or settings.MAXLOOKING_PRODUCTION_ENABLED


STAGING = Portal("test-id.power-up.lu", "test.crush.lu", "test.maxlooking.lu", True)
PRODUCTION = Portal("id.power-up.lu", "crush.lu", "maxlooking.lu", False)


def current_portal():
    if settings.POWERUP_ID_DASHBOARD_ENABLED:
        return {"staging": STAGING, "production": PRODUCTION}.get(
            getattr(settings, "DJANGO_ENV", None)
        )
    return None


def portal_for_request(request):
    portal = current_portal()
    if portal and request.get_host().lower() == portal.host and request.is_secure():
        return portal
    return None
