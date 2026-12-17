"""Link between a Crush.lu event and its Eventbrite listing.

Eventbrite is a *mirror* of a crush.lu event, never the place where seats are
booked: the listing carries a free "info only" ticket that sends people to
crush.lu. The only thing synced is whether that ticket is on sale. When the
crush.lu event stops taking public sign-ups (full, past its registration
deadline, cancelled or unpublished) every linked ticket class is hidden on
Eventbrite; when a seat frees up again they are shown again.

A row per linked event rather than columns on MeetupEvent, for the same reason
as ``EchoExperienceSync`` and ``GoogleLocalPostSync``: the bookkeeping (last
state pushed, last error, timestamps) would bury an already very long model.

Unlike those two, the listing is created by hand on Eventbrite and only its id
is pasted here, so deleting the event may cascade: nothing is lost that cannot
be re-entered.

Service: ``crush_lu/services/eventbrite.py``.
Spec: ai-memory-hub/specs/2026-12-16-crush-eventbrite-seat-sync.md
"""

from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

_digits = RegexValidator(r"^\d+$", _("Enter the numeric Eventbrite ID."))
_digit_list = RegexValidator(
    r"^\s*(\d+\s*(,\s*\d+\s*)*)?$",
    _("Enter numeric ticket class IDs separated by commas, or leave empty."),
)


class EventbriteListingSync(models.Model):
    """One crush.lu event mirrored by one Eventbrite listing."""

    class SaleState(models.TextChoices):
        # Nothing has been pushed yet.
        UNKNOWN = "unknown", _("Not synced yet")
        # The linked ticket classes are visible and on sale.
        OPEN = "open", _("On sale")
        # The linked ticket classes are hidden: crush.lu is full or closed.
        CLOSED = "closed", _("Closed")

    event = models.OneToOneField(
        "crush_lu.MeetupEvent",
        on_delete=models.CASCADE,
        related_name="eventbrite_sync",
        help_text=_("The Crush.lu event this Eventbrite listing mirrors."),
    )
    eventbrite_event_id = models.CharField(
        max_length=32,
        validators=[_digits],
        help_text=_(
            "The number in the Eventbrite event URL, e.g. 2006913983750 in "
            "eventbrite.com/e/…-2006913983750."
        ),
    )
    ticket_class_ids = models.CharField(
        max_length=255,
        blank=True,
        default="",
        validators=[_digit_list],
        help_text=_(
            "Optional. Comma-separated Eventbrite ticket class IDs to open and "
            "close. Empty means every ticket class on the listing."
        ),
    )
    is_active = models.BooleanField(
        default=True,
        help_text=_(
            "Untick to stop syncing this listing without unlinking it. Nothing "
            "on Eventbrite changes when you untick it."
        ),
    )
    sale_state = models.CharField(
        max_length=10,
        choices=SaleState.choices,
        default=SaleState.UNKNOWN,
        help_text=_("What crush.lu last pushed to Eventbrite."),
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_attempted_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Eventbrite listing")
        verbose_name_plural = _("Eventbrite listings")
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.event_id} -> Eventbrite {self.eventbrite_event_id}"

    @property
    def public_url(self):
        return f"https://www.eventbrite.com/e/{self.eventbrite_event_id}"

    def ticket_class_id_list(self):
        return [
            part.strip() for part in self.ticket_class_ids.split(",") if part.strip()
        ]

    def mark_success(self, sale_state):
        now = timezone.now()
        self.sale_state = sale_state
        self.last_synced_at = now
        self.last_attempted_at = now
        self.last_error = ""
        self.save(
            update_fields=[
                "sale_state",
                "last_synced_at",
                "last_attempted_at",
                "last_error",
                "updated_at",
            ]
        )

    def mark_failure(self, error):
        """Record a failed push. ``sale_state`` stays what Eventbrite last accepted."""
        self.last_attempted_at = timezone.now()
        self.last_error = str(error)[:2000]
        self.save(update_fields=["last_attempted_at", "last_error", "updated_at"])
