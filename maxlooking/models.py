import uuid
from typing import ClassVar

from django.conf import settings
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

# Bump whenever the onboarding agreement changes. Existing members must opt in again.
POLICY_VERSION = "beta-2"


class MaxLookingConsent(models.Model):
    """One membership period. Withdrawal closes it without changing shared identity."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    policy_version = models.CharField(max_length=32)
    accepted_at = models.DateTimeField(default=timezone.now)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(withdrawn_at__isnull=True),
                name="maxlooking_one_open_consent",
            )
        ]


class Photo(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Awaiting review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    class Reason(models.TextChoices):
        SUBJECT = "subject", "Use a solo photo of yourself as an adult."
        CONTENT = "content", "Choose a suitable, non-explicit photo."
        PRIVACY = "privacy", "Remove identifying or sensitive details."
        QUALITY = "quality", "Choose a clearer photo."

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(
        max_length=12, choices=Status, default=Status.PENDING, db_index=True
    )
    reason = models.CharField(max_length=12, choices=Reason, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True)

    class Meta:
        permissions = (("moderate_photo", "Review pending MaxLooking photos"),)


class BlobRemoval(models.Model):
    """Survives account deletion and transient storage outages."""

    photo_id = models.UUIDField(primary_key=True)
    due = models.DateTimeField(default=timezone.now, db_index=True)


@receiver(post_delete, sender=Photo)
def schedule_removal(sender, instance, using, **kwargs):
    from .photos import remove_blob

    photo_id = instance.pk
    BlobRemoval.objects.using(using).update_or_create(
        photo_id=photo_id, defaults={"due": timezone.now()}
    )
    transaction.on_commit(
        lambda: remove_blob(photo_id, using), using=using, robust=True
    )
