"""Seed sample coaching offers and a workshop on test.crush.lu (staging only).

Thread "Build coaching offers on crush.lu" (2026-11-29): the same sample data
as the PR screenshots, so /coaching/ can be checked on staging. Two of the
three offers are given by both coaches (several coaches per offer). Uses the
staging database's own active coaches (the first two, or the ones named with
--coach). Idempotent: running it again updates the samples in place.

    /antenv/bin/python manage.py seed_coaching_samples
    /antenv/bin/python manage.py seed_coaching_samples --coach david@example.com --coach sarah@example.com
"""

from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from crush_lu.services.staging_playground import playground_enabled

OFFERS = (
    # (coach indexes, title, description, format, minutes, price, share %)
    (
        (0, 1),
        "Free intro call",
        "15 minutes to get to know each other and see how a coach can help you.",
        "video",
        15,
        Decimal("0"),
        0,
    ),
    (
        (1,),
        "Profile review",
        "We go through your photos and your profile text together and make "
        "them stand out.",
        "video",
        45,
        Decimal("35"),
        60,
    ),
    (
        (0, 1),
        "First date coaching",
        "Before your next date: what to say, where to go, how to relax. In "
        "person in Luxembourg City.",
        "in_person",
        60,
        Decimal("49"),
        60,
    ),
)

WORKSHOP_TITLE = "Confident first dates workshop"


class Command(BaseCommand):
    help = "Seed sample coaching offers and a workshop (staging or local DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--coach",
            action="append",
            default=[],
            help="Email of an active coach to give the samples to (repeat for "
            "a second coach). Default: the first two active coaches.",
        )

    def handle(self, *args, **options):
        from crush_lu.models import CoachingOffer, CrushCoach, MeetupEvent

        if not playground_enabled():
            raise CommandError(
                "Sample coaching data can only be seeded on staging "
                "(DJANGO_ENV=staging) or in local DEBUG."
            )

        active = CrushCoach.objects.filter(
            is_active=True, user__is_active=True
        ).select_related("user")
        if options["coach"]:
            coaches = []
            for email in options["coach"]:
                coach = active.filter(user__email__iexact=email).first()
                if coach is None:
                    raise CommandError(f"No active coach with email {email}.")
                coaches.append(coach)
        else:
            coaches = list(active.order_by("pk")[:2])
        if not coaches:
            raise CommandError("No active coach found on this database.")
        if len(coaches) == 1:
            coaches.append(coaches[0])  # one coach gives every sample offer

        with transaction.atomic():
            for order, (
                indexes,
                title,
                description,
                fmt,
                minutes,
                price,
                share,
            ) in enumerate(OFFERS, start=1):
                offer, created = CoachingOffer.objects.update_or_create(
                    title=title,
                    defaults={
                        "description": description,
                        "format": fmt,
                        "duration_minutes": minutes,
                        "price": price,
                        "coach_share_percent": share,
                        "is_active": True,
                        "sort_order": order,
                    },
                )
                offer.coaches.set({coaches[i] for i in indexes})
                names = ", ".join(
                    sorted(
                        c.user.first_name or c.user.username
                        for c in offer.coaches.all()
                    )
                )
                verb = "Created" if created else "Updated"
                self.stdout.write(f"  {verb} offer: {offer} ({names})")

            start = (timezone.now() + timedelta(days=12)).replace(
                hour=18, minute=30, second=0, microsecond=0
            )
            event, created = MeetupEvent.objects.update_or_create(
                title=WORKSHOP_TITLE,
                event_type="coaching_workshop",
                defaults={
                    "description": "Small group, 90 minutes. Practise first "
                    "conversations with a coach and other members.",
                    "date_time": start,
                    "duration_minutes": 90,
                    "location": "Luxembourg",
                    "address": "Luxembourg City",
                    "max_participants": 12,
                    "registration_deadline": start - timedelta(days=1),
                    "registration_fee": Decimal("15"),
                    "is_published": True,
                    "is_cancelled": False,
                },
            )
            event.coaches.add(coaches[0])
            verb = "Created" if created else "Updated"
            self.stdout.write(f"  {verb} workshop: {event.title} (id {event.pk})")

        for coach in dict.fromkeys(coaches):
            if not coach.has_coaching_planning:
                name = coach.user.first_name or coach.user.username
                self.stdout.write(
                    self.style.WARNING(
                        f"  {name} is not listed on /coaching/ yet: add "
                        "weekly hours in Coach Settings, or switch to "
                        "Spontaneous (members request, the coach calls back)."
                    )
                )

        self.stdout.write(
            self.style.SUCCESS(
                "Done. Check /coaching/ (COACHING_OFFERS_ENABLED must be on for "
                "members; staff always see it)."
            )
        )
