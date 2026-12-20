from time import monotonic

from django.core.management.base import BaseCommand
from django.utils import timezone

from maxlooking.models import BlobRemoval
from maxlooking.photos import remove_blob


def retry_due(seconds=None):
    deadline = None if seconds is None else monotonic() + seconds
    ids = (
        BlobRemoval.objects.filter(due__lte=timezone.now())
        .order_by("due", "pk")
        .values_list("pk", flat=True)[:500]
    )
    processed = []
    for photo_id in list(ids):
        if deadline is not None and monotonic() >= deadline:
            break
        remove_blob(photo_id)
        processed.append(photo_id)
    return {
        "processed": len(processed),
        "rescheduled": BlobRemoval.objects.filter(pk__in=processed).count(),
        "remaining_due": BlobRemoval.objects.filter(due__lte=timezone.now()).count(),
    }


class Command(BaseCommand):
    help = "Retry pending MaxLooking deletions and clean up interrupted uploads."

    def handle(self, **options):
        retry_due()
