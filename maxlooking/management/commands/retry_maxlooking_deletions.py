from django.core.management.base import BaseCommand
from django.utils import timezone

from maxlooking.models import BlobRemoval
from maxlooking.photos import remove_blob


class Command(BaseCommand):
    help = "Retry pending MaxLooking deletions and clean up interrupted uploads."

    def handle(self, **options):
        ids = (
            BlobRemoval.objects.filter(due__lte=timezone.now())
            .order_by("due")
            .values_list("pk", flat=True)[:500]
        )
        for photo_id in list(ids):
            remove_blob(photo_id)
