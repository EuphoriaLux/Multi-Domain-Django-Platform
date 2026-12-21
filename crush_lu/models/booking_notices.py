"""Durable delivery record for one booking email or push.

Today every booking notice (registration received, payment confirmed,
waitlist promotion, cancellation) is sent inline or in ``on_commit`` and never
retried: a mail outage, or a worker that dies after the commit, loses it with
only a log line. A ``BookingNotice`` row is written in the same transaction as
the state change it announces, so the notice commits with it, and is then
delivered by ``crush_lu.services.notice_outbox`` with a lease, backoff and a
terminal ``failed`` state that staff can see.

The dedupe key is ``kind:registration:<pk>:<cycle>[:payment:<pk>]``. ``cycle``
is the registration's current application cycle (its ``registered_at``), so a
member who cancels and registers again gets a fresh notice, while a repeated
webhook, a double click or a retried request lands on the same row.

Shipped dormant behind ``BOOKING_NOTICE_OUTBOX_ENABLED`` (off / shadow / on).
Design: registration reliability plan, PR 2 (2026-12-21).
"""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class BookingNotice(models.Model):
    class Kind(models.TextChoices):
        REGISTRATION_RECEIVED = "registration_received", _("Registration received")
        WAITLIST_JOINED = "waitlist_joined", _("Joined the waitlist")
        PAYMENT_PENDING = "payment_pending", _("Seat held, payment pending")
        PAYMENT_CONFIRMED = "payment_confirmed", _("Payment confirmed")
        WAITLIST_PROMOTED = "waitlist_promoted", _("Promoted from the waitlist")
        CANCELLATION_CONFIRMED = "cancellation_confirmed", _("Cancellation confirmed")
        RELEASED_SEAT_CREDIT = "released_seat_credit", _("Credit for a released seat")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        SENDING = "sending", _("Sending")
        SENT = "sent", _("Sent")
        # Consent or ban said no: nothing to send, nothing to retry.
        SUPPRESSED = "suppressed", _("Suppressed by consent")
        # The state it announced no longer holds (seat cancelled meanwhile).
        STALE = "stale", _("Stale")
        # Out of attempts: shows in the attention queue.
        FAILED = "failed", _("Failed")
        # Shadow mode: recorded only, the old inline path still sends.
        SHADOW = "shadow", _("Recorded in shadow mode")

    kind = models.CharField(max_length=32, choices=Kind.choices, db_index=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    dedupe_key = models.CharField(max_length=128, unique=True)
    registration = models.ForeignKey(
        "crush_lu.EventRegistration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="booking_notices",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="booking_notices",
    )
    source_payment = models.ForeignKey(
        "crush_lu.PaymentTransaction",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="booking_notices",
    )
    # Snapshots survive account erasure (the FKs above go NULL).
    event_id_snapshot = models.PositiveBigIntegerField(null=True, db_index=True)
    registration_id_snapshot = models.PositiveBigIntegerField(null=True)
    payload = models.JSONField(default=dict, blank=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    claim_token = models.UUIDField(null=True, blank=True, editable=False)
    claimed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=255, blank=True, default="")
    channels_reached = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Comma-separated: email, push, bell.",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [
            models.Index(
                fields=["status", "next_attempt_at"],
                name="booking_notice_due_idx",
            ),
        ]

    def __str__(self):
        return f"{self.kind} notice {self.pk} ({self.status})"
