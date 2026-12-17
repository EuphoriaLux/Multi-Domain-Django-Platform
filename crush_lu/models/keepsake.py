"""Private sequels. Keep drafts and rehearsals out of original journey progress."""

from django.conf import settings
from django.db import models


class Keepsake(models.Model):
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    recipient = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, related_name="+"
    )
    active = models.BooleanField(default=False)
    story = models.JSONField()
    preview = models.JSONField(default=dict)
    progress = models.JSONField(default=dict)
    replies = models.JSONField(default=dict)


class KeepsakeMedia(models.Model):
    # Small, bounded private assets. No public media URL or long-lived SAS.
    book = models.ForeignKey(Keepsake, on_delete=models.CASCADE, related_name="assets")
    chapter = models.PositiveSmallIntegerField()
    slot = models.PositiveSmallIntegerField()
    mime = models.CharField(max_length=32)
    content = models.BinaryField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["book", "chapter", "slot"], name="keepsake_asset_slot"
            ),
        ]
