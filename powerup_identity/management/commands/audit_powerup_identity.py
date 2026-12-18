"""Aggregate account inventory. Never load OAuth tokens or client credentials."""

import json

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db.models import Count, Exists, OuterRef

from crush_lu.models.profiles import UserDataConsent
from powerup_identity.services import current_periods, enabled


class Command(BaseCommand):
    help = (
        "Print aggregate Power-Up identity counts as JSON without modifying accounts."
    )

    def handle(self, **options):
        users = get_user_model().objects.all()
        active = users.filter(is_active=True)
        consent = UserDataConsent.objects.filter(user_id=OuterRef("pk"))
        verified = EmailAddress.objects.filter(user_id=OuterRef("pk"), verified=True)
        current = current_periods(OuterRef("pk"))
        crush = consent.filter(crushlu_consent_given=True, crushlu_banned=False)
        social = SocialAccount.objects.filter(user_id=OuterRef("pk"))
        # Fixed keys only: custom provider identifiers can contain tenant information.
        counts = active.aggregate(
            active=Count("pk"),
            missing_consent_record=Count("pk", filter=~Exists(consent)),
            powerup_consent=Count(
                "pk", filter=Exists(consent.filter(powerup_consent_given=True))
            ),
            verified_email=Count("pk", filter=Exists(verified)),
            social_login=Count("pk", filter=Exists(social)),
            crush_members=Count("pk", filter=Exists(crush)),
            maxlooking_members=Count("pk", filter=Exists(current) & Exists(verified)),
            maxlooking_unverified=Count(
                "pk", filter=Exists(current) & ~Exists(verified)
            ),
        )
        report = {
            "pilot_enabled": enabled(),
            "inactive": users.filter(is_active=False).count(),
            "active_accounts": counts,
            "facebook_application_count": SocialApp.objects.filter(
                provider="facebook"
            ).count(),
            "google_application_count": SocialApp.objects.filter(
                provider="google"
            ).count(),
        }
        self.stdout.write(json.dumps(report, sort_keys=True))
