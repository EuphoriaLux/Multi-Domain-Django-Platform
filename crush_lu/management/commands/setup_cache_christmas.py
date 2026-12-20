"""Attach the four-market Christmas walk to one existing Crush Cache event."""

from django.core.management.base import BaseCommand, CommandError

from crush_lu.services.cache_christmas import (
    ChristmasSetupUnavailable,
    setup_christmas_hunt,
)


class Command(BaseCommand):
    help = (
        "Prepare a draft Christmas market hunt for eight players. "
        "Leaves the event, registrations and any existing hunt unchanged."
    )

    def add_arguments(self, parser):
        parser.add_argument("--event-id", type=int, required=True)
        parser.add_argument(
            "--coach-id",
            type=int,
            required=True,
            help="ID of an active CrushCoach assigned to this event (not the user ID).",
        )

    def handle(self, *args, **options):
        try:
            hunt, created = setup_christmas_hunt(
                options["event_id"], options["coach_id"]
            )
        except ChristmasSetupUnavailable as exc:
            raise CommandError(str(exc)) from exc

        if not created:
            if not hunt.rotation_mode:
                raise CommandError("This event already has a hunt. Nothing changed.")
            self.stdout.write(
                self.style.WARNING(
                    f"Event {hunt.event_id} already has rotation hunt {hunt.pk}. "
                    "Nothing changed."
                )
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Created draft hunt {hunt.pk} for event {hunt.event_id}. "
                "Four GPS stations, seven rounds and two empty teams. "
                "Check all coordinates and radii on site and assign four players "
                "to each team before starting."
            )
        )
