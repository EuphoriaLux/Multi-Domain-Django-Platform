"""Seed a demo for the verification call and live coach presentation.

Staging or local DEBUG only. Creates one member waiting for the
verification call (a man, 32, looking for women 25-40, phone verified) and
five Connect members who may be presented to him, each with a generated
photo. Idempotent: running it again resets the demo members and ends any
open presentation for the caller.

    python manage.py seed_coach_presentation_demo

Then sign in as an active coach, open the call queue, and press Call on
"Lukas". Sign in as demo_caller@example.com (password printed at the end)
in a second browser to join with the code at /id/live/.
"""

import io
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from crush_lu.services.staging_playground import playground_enabled

PASSWORD = "demo-presentation-1"
CALLER = ("demo_caller", "Lukas")
CANDIDATES = (
    # (username, first name, age, languages, photo colour)
    ("demo_anna", "Anna", 29, ["fr", "en"], (212, 160, 224)),
    ("demo_bea", "Bea", 32, ["de", "fr"], (236, 166, 198)),
    ("demo_clara", "Clara", 30, ["en"], (166, 196, 236)),
    ("demo_dina", "Dina", 35, ["lb", "de"], (170, 220, 190)),
    ("demo_eva", "Eva", 27, ["fr"], (240, 200, 150)),
)


def _born(age):
    return date(date.today().year - age, 1, 1)


def _photo(colour):
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (600, 600), colour)
    draw = ImageDraw.Draw(img)
    draw.ellipse((210, 120, 390, 300), fill="white")
    draw.rectangle((160, 330, 440, 600), fill="white")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return ContentFile(buf.getvalue())


class Command(BaseCommand):
    help = "Seed a verification call + live presentation demo (staging or local DEBUG only)."

    def handle(self, *args, **options):
        if not playground_enabled():
            raise CommandError(
                "The presentation demo can only be seeded on staging "
                "(DJANGO_ENV=staging) or in local DEBUG."
            )
        from crush_lu.models import CrushCoach

        if not CrushCoach.objects.filter(is_active=True).exists():
            raise CommandError("No active coach found: create one first.")

        with transaction.atomic():
            caller = self._caller()
            for spec in CANDIDATES:
                self._candidate(*spec)

        self.stdout.write(
            self.style.SUCCESS(
                f"Demo ready. Caller: {caller.email} / {PASSWORD} "
                f"(profile {caller.crushprofile.pk}). Coach page: "
                f"/en/coach/call/{caller.crushprofile.pk}/"
            )
        )

    def _user(self, username, first_name):
        from crush_lu.models.profiles import UserDataConsent

        User = get_user_model()
        user, _ = User.objects.get_or_create(
            username=username, defaults={"email": f"{username}@example.com"}
        )
        user.first_name = first_name
        user.is_active = True
        user.last_login = timezone.now() - timedelta(days=1)
        user.set_password(PASSWORD)
        user.save()
        consent, _ = UserDataConsent.objects.get_or_create(user=user)
        consent.crushlu_consent_given = True
        consent.save(update_fields=["crushlu_consent_given"])
        return user

    def _caller(self):
        from crush_lu.models import CrushProfile
        from crush_lu.services.coach_presentation import end_open_presentations

        user = self._user(*CALLER)
        CrushProfile.objects.update_or_create(
            user=user,
            defaults={
                "gender": "M",
                "date_of_birth": _born(32),
                "location": "Luxembourg City",
                "verification_status": "pending",
                "is_approved": False,
                "is_active": True,
                "phone_number": "+352621000000",
                "phone_verified": True,
                "preferred_genders": ["F"],
                "preferred_age_min": 25,
                "preferred_age_max": 40,
                "event_languages": ["en", "fr"],
            },
        )
        end_open_presentations(user)
        return user

    def _candidate(self, username, first_name, age, languages, colour):
        from allauth.socialaccount.models import SocialAccount

        from crush_lu.models import (
            CrushConnectMembership,
            CrushProfile,
            PublishedProfilePhoto,
        )

        user = self._user(username, first_name)
        profile, _ = CrushProfile.objects.update_or_create(
            user=user,
            defaults={
                "gender": "F",
                "date_of_birth": _born(age),
                "location": "Luxembourg City",
                "verification_status": "verified",
                "is_approved": True,
                "is_active": True,
                "event_languages": languages,
            },
        )
        if not profile.photo_1:
            profile.photo_1.save("photo1.jpg", _photo(colour), save=False)
        key = profile.photo_1.name
        profile.photo_review_status = "approved"
        profile.photo_review_key = key
        profile.save(
            update_fields=["photo_1", "photo_review_status", "photo_review_key"]
        )
        PublishedProfilePhoto.objects.update_or_create(
            profile=profile, photo_field="photo_1", defaults={"photo_key": key}
        )
        CrushConnectMembership.objects.update_or_create(
            user=user,
            defaults={
                "onboarded_at": timezone.now(),
                "photo_share_consent": True,
                "languages": languages,
                "preferred_genders": ["M"],
                "preferred_age_min": 25,
                "preferred_age_max": 45,
            },
        )
        SocialAccount.objects.get_or_create(
            user=user, provider="luxid", defaults={"uid": f"luxid_{username}"}
        )
