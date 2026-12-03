"""A member's free request for a different coach (Tom, 2026-12-03).

The coach who verifies a member becomes their coach. Choosing another coach
is a Premium perk, but a member who had a bad experience must be able to ask
for someone else for free: the request lands in the crush-admin, where staff
pick the new coach and mark it resolved.
"""

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class CoachChangeRequest(models.Model):
    REASON_CHOICES = [
        ("language", _("We don't speak the same language well")),
        ("no_click", _("We didn't get along")),
        ("uncomfortable", _("I felt uncomfortable")),
        ("other", _("Something else")),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="coach_change_requests",
    )
    current_coach = models.ForeignKey(
        "crush_lu.CrushCoach",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The member's coach when they asked.",
    )
    reason = models.CharField(max_length=20, choices=REASON_CHOICES)
    note = models.TextField(blank=True, max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)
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
        ordering = ["-created_at"]
        verbose_name = "Coach change request"
        verbose_name_plural = "Coach change requests"

    def __str__(self):
        return f"Coach change request #{self.pk} ({self.user_id})"

    @property
    def is_open(self):
        return self.resolved_at is None
