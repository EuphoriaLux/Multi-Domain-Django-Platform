"""Deployment-time configuration checks for the azureproject settings.

``ERASURE_DIGEST_KEY`` keys the digests in ``hub.ErasedPhoneNumber`` (GDPR
erasure tombstones) and in ``crush_lu.ReturnBlock`` (the fingerprints that
keep a ban or a rejection by the team in force after the member deletes their
account, kept for three years). It must be a dedicated key that is never
rotated: the numbers and addresses are gone after erasure, so a digest cannot
be rebuilt, and falling back to ``SECRET_KEY`` would orphan every row when
that key is rotated. The
Bicep configuration does not provision it, so a redeploy from infra, or a
manually configured production slot losing the setting, would silently fall
back. This module makes that loud without blocking startup: the staging slot
legitimately has no key (the setting is slot-sticky on production only), and a
hard failure there would break every staging deploy.
"""

import os

from django.conf import settings
from django.core.checks import Tags, Warning, register

ERASURE_KEY_CHECK_ID = "azureproject.W001"
CONNECT_ACTIVITY_CHECK_ID = "azureproject.W002"


def is_production_slot(environ=None):
    """True on the Azure production slot (not staging, not local/CI)."""
    environ = os.environ if environ is None else environ
    if "WEBSITE_HOSTNAME" not in environ:
        return False
    return environ.get("WEBSITE_SLOT_NAME", "").strip().lower() in ("", "production")


@register(Tags.security, deploy=True)
def check_connect_activity_pin(app_configs, **kwargs):
    """Warn while shared sign-in is open and a rollback could expose profiles."""
    if not is_production_slot() or settings.CRUSH_CONNECT_REQUIRE_ACTIVITY:
        return []
    if not (
        settings.MAXLOOKING_PRODUCTION_ENABLED or settings.POWERUP_ID_DASHBOARD_ENABLED
    ):
        return []
    return [
        Warning(
            "Closing both shared sign-in hosts could make dormant Crush Connect "
            "profiles visible again through their shared last_login.",
            hint=(
                "Set CRUSH_CONNECT_REQUIRE_ACTIVITY=true as a production slot "
                "setting and retain it across rollbacks and swaps."
            ),
            id=CONNECT_ACTIVITY_CHECK_ID,
        )
    ]


def erasure_key_problem(environ=None):
    """A human-readable problem string, or ``None`` when the key is fine."""
    if not is_production_slot(environ):
        return None
    if getattr(settings, "ERASURE_DIGEST_KEY", ""):
        return None
    return (
        "ERASURE_DIGEST_KEY is not set on the production slot: erased phone "
        "number tombstones, and the fingerprints that keep a ban or a "
        "rejection in force after a deletion, fall back to SECRET_KEY and "
        "will be orphaned when it is rotated."
    )


@register(Tags.security, deploy=True)
def check_erasure_digest_key(app_configs, **kwargs):
    problem = erasure_key_problem()
    if problem is None:
        return []
    return [
        Warning(
            problem,
            hint=(
                "Set a dedicated, never-rotated ERASURE_DIGEST_KEY as a "
                "slot-sticky App Service setting on the production slot "
                "(see README 'Production Environment Variables')."
            ),
            id=ERASURE_KEY_CHECK_ID,
        )
    ]
