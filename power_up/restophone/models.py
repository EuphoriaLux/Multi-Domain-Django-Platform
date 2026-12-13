"""Database models for Restophone table-to-table WebRTC phones."""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta

from django.db import models
from django.utils import timezone

from .i18n import DEFAULT_SUBTITLES, default_icebreakers, kiosk_strings


def _generate_device_token() -> str:
    return secrets.token_urlsafe(16)


class RestophoneVenue(models.Model):
    """A venue or live event night running Restophone table tablets."""

    class Branding(models.TextChoices):
        CRUSH = "crush", "Crush.lu"
        POWERUP = "powerup", "Power Up"
        MAMA_SHELTER = "mamashelter", "Mama Shelter x Crush.lu"
        CUSTOM = "custom", "Custom"

    class Language(models.TextChoices):
        EN = "en", "English"
        FR = "fr", "Français"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=160)
    slug = models.SlugField(unique=True)
    branding = models.CharField(
        max_length=20,
        choices=Branding.choices,
        default=Branding.CRUSH,
    )
    language = models.CharField(
        max_length=5,
        choices=Language.choices,
        default=Language.EN,
        help_text="Language of the guest-facing table tablet screen.",
    )
    display_title = models.CharField(max_length=120, blank=True)
    subtitle = models.CharField(
        max_length=200,
        blank=True,
        default="Pick a table to start a conversation",
    )
    is_live = models.BooleanField(default=True)
    broadcast_message = models.CharField(max_length=240, blank=True)
    icebreakers = models.TextField(
        blank=True,
        help_text="One icebreaker prompt per line. Leave blank for defaults.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)

    def __str__(self) -> str:
        return self.name

    @property
    def effective_title(self) -> str:
        if self.display_title.strip():
            return self.display_title.strip()
        if self.branding == self.Branding.CRUSH:
            return "Crush.lu"
        if self.branding == self.Branding.POWERUP:
            return "Power Up"
        if self.branding == self.Branding.MAMA_SHELTER:
            return "Mama Shelter"
        return self.name

    @property
    def effective_subtitle(self) -> str:
        """Subtitle, translated when the venue still uses the English default."""
        subtitle = self.subtitle.strip()
        if not subtitle or subtitle == DEFAULT_SUBTITLES["en"]:
            return DEFAULT_SUBTITLES.get(self.language, DEFAULT_SUBTITLES["en"])
        return subtitle

    def kiosk_strings(self) -> dict[str, str]:
        return kiosk_strings(self.language, self.branding)

    def icebreaker_list(self) -> list[str]:
        lines = [line.strip() for line in self.icebreakers.splitlines() if line.strip()]
        return lines if lines else default_icebreakers(self.language, self.branding)


class RestophoneTable(models.Model):
    """A physical table tablet authenticated by a rotatable URL token."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    venue = models.ForeignKey(
        RestophoneVenue,
        related_name="tables",
        on_delete=models.CASCADE,
    )
    number = models.PositiveSmallIntegerField(default=1)
    label = models.CharField(max_length=40)
    device_token = models.CharField(
        max_length=32,
        unique=True,
        db_index=True,
        blank=True,
    )
    is_active = models.BooleanField(default=True)
    dnd_enabled = models.BooleanField(default=False)
    is_blocked = models.BooleanField(default=False)

    last_seen_at = models.DateTimeField(null=True, blank=True)
    battery_pct = models.SmallIntegerField(null=True, blank=True)
    is_charging = models.BooleanField(default=False)
    handset_connected = models.BooleanField(null=True, blank=True)
    handset_name = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ("number", "label")
        constraints = [
            models.UniqueConstraint(
                fields=("venue", "label"),
                name="uniq_restophone_table_label_per_venue",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.venue.name} — {self.label}"

    def save(self, *args, **kwargs):
        if not self.device_token:
            self.device_token = _generate_device_token()
        super().save(*args, **kwargs)

    def rotate_token(self, save: bool = True) -> str:
        self.device_token = _generate_device_token()
        if save:
            self.save(update_fields=["device_token"])
        return self.device_token

    @property
    def is_online(self) -> bool:
        return bool(
            self.last_seen_at
            and (timezone.now() - self.last_seen_at) <= timedelta(seconds=90)
        )


class RestophoneCall(models.Model):
    """Audit and state record for a table-to-table call."""

    class Status(models.TextChoices):
        RINGING = "ringing", "Ringing"
        ACTIVE = "active", "Active"
        ENDED = "ended", "Ended"
        MISSED = "missed", "Missed"
        DECLINED = "declined", "Declined"
        TERMINATED_BY_HOST = "terminated_by_host", "Terminated by host"

    ACTIVE_STATUSES = (Status.RINGING, Status.ACTIVE)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    venue = models.ForeignKey(
        RestophoneVenue,
        related_name="calls",
        on_delete=models.CASCADE,
    )
    caller_table = models.ForeignKey(
        RestophoneTable,
        related_name="outgoing_calls",
        on_delete=models.CASCADE,
    )
    callee_table = models.ForeignKey(
        RestophoneTable,
        related_name="incoming_calls",
        on_delete=models.CASCADE,
    )
    status = models.CharField(
        max_length=24,
        choices=Status.choices,
        default=Status.RINGING,
    )
    started_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-started_at",)

    def __str__(self) -> str:
        return f"{self.caller_table.label} -> {self.callee_table.label} ({self.status})"


class RestophoneAlert(models.Model):
    """Safety or assistance alert raised by a table tablet to the venue host."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    venue = models.ForeignKey(
        RestophoneVenue,
        related_name="alerts",
        on_delete=models.CASCADE,
    )
    from_table = models.ForeignKey(
        RestophoneTable,
        related_name="sent_alerts",
        on_delete=models.CASCADE,
    )
    reported_table = models.ForeignKey(
        RestophoneTable,
        related_name="received_alerts",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    note = models.CharField(max_length=240, blank=True)
    resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"Alert from {self.from_table.label} ({'resolved' if self.resolved else 'open'})"
