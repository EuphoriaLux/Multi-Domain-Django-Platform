"""Durable staff case for an event payment that no automatic rule settled.

Before this, a capture that landed on a seat that was no longer held, at a
price that had changed, twice for one seat or after door cash, ended as a log
line (sometimes a ``failure_reason``) and nothing a person would see. A case
is opened in the same transaction that records the payment, so a PAID row can
never commit without one. Money is still moved by hand where it always was
(Mollie dashboard, registration admin, credit admin): a case only records what
needs a decision and who closed it.

Design: registration reliability plan, PR 1 (2026-12-21).
"""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class BookingCase(models.Model):
    class Kind(models.TextChoices):
        CAPTURE_WITHOUT_SEAT = "capture_without_seat", _(
            "Payment on a registration that holds no seat"
        )
        STALE_PRICE = "stale_price", _("Payment at a price that has changed")
        DUPLICATE_CAPTURE = "duplicate_capture", _("Second payment for one seat")
        CAPTURE_AFTER_MANUAL = "capture_after_manual", _(
            "Card payment after cash or a manual receipt"
        )
        UNATTRIBUTED_CAPTURE = "unattributed_capture", _(
            "Payment without a registration"
        )
        AMOUNT_MISMATCH = "amount_mismatch", _("Provider charged another amount")
        PAYMENT_UNCERTAIN = "payment_uncertain", _("Payment still unsettled")

    class Status(models.TextChoices):
        OPEN = "open", _("Open")
        RESOLVED = "resolved", _("Resolved")

    kind = models.CharField(max_length=32, choices=Kind.choices, db_index=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.OPEN, db_index=True
    )
    # One case per kind and payment: webhook repeats and reconcile passes
    # reach the same branch again and must not open a second one.
    dedupe_key = models.CharField(max_length=96, unique=True)
    payment = models.ForeignKey(
        "crush_lu.PaymentTransaction",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="booking_cases",
    )
    registration = models.ForeignKey(
        "crush_lu.EventRegistration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="booking_cases",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="booking_cases",
    )
    # Snapshots survive erasure of the rows above (SET_NULL): the reference,
    # amount and ids are what staff need to find the charge in Mollie.
    payment_reference = models.CharField(max_length=100, blank=True)
    provider_payment_id = models.CharField(max_length=64, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, null=True)
    event_id_snapshot = models.PositiveBigIntegerField(null=True, db_index=True)
    registration_id_snapshot = models.PositiveBigIntegerField(null=True)
    detail = models.TextField(blank=True)
    opened_at = models.DateTimeField(auto_now_add=True, db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    resolution_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-opened_at", "-pk"]
        verbose_name = _("Booking case")
        verbose_name_plural = _("Booking cases")
        indexes = [
            models.Index(fields=["status", "kind"], name="booking_case_queue_idx")
        ]

    def __str__(self):
        return f"{self.get_kind_display()} ({self.payment_reference or self.pk})"
