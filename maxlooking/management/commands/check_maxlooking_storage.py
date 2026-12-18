from django.core.files.storage import storages
from django.core.management.base import BaseCommand, CommandError

from maxlooking.storage import PrivatePhotos


class Command(BaseCommand):
    help = "Check Azure location, replication and container privacy without uploading any data."

    def handle(self, **options):
        backend = storages["maxlooking_private"]
        if not isinstance(backend, PrivatePhotos) or not backend.configured:
            raise CommandError(
                "Configure MAXLOOKING_LU_RESOURCE_ID and a private container."
            )
        try:
            backend.verified_container()
        except Exception as exc:
            raise CommandError(
                f"Unable to verify Luxembourg storage ({type(exc).__name__})."
            ) from exc
        self.stdout.write(
            self.style.SUCCESS("Azure location and private container checks passed.")
        )
