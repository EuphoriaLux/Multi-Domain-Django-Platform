import uuid

from django.db import models


class EventAlertSubscription(models.Model):
    """Independent double opt-in. Never enroll these addresses in newsletters."""

    email = models.EmailField()
    environment = models.CharField(max_length=16)
    language = models.CharField(max_length=2)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    requested_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # Includes the baseline at confirmation and later dispatch claims.
    seen = models.ManyToManyField("MeetupEvent", related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["environment", "email"], name="unique_event_alert"
            )
        ]
