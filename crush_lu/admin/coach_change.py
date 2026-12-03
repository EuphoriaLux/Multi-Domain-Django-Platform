"""Crush-admin for members' free requests for a different coach.

Staff change the member's coach on their profile ("Assigned coach"), then
mark the request resolved here.
"""

from django.contrib import admin
from django.utils import timezone


class CoachChangeRequestAdmin(admin.ModelAdmin):
    list_display = ("user", "current_coach", "reason", "created_at", "resolved_at")
    list_filter = ("reason", ("resolved_at", admin.EmptyFieldListFilter))
    search_fields = ("user__email", "user__first_name", "user__last_name", "note")
    raw_id_fields = ("user", "current_coach")
    readonly_fields = ("user", "current_coach", "reason", "note", "created_at")
    fields = (
        "user",
        "current_coach",
        "reason",
        "note",
        "created_at",
        "resolved_at",
        "resolved_by",
        "resolution_note",
    )
    actions = ["mark_resolved"]

    @admin.action(description="Mark selected requests resolved")
    def mark_resolved(self, request, queryset):
        updated = queryset.filter(resolved_at__isnull=True).update(
            resolved_at=timezone.now(), resolved_by=request.user
        )
        self.message_user(request, f"{updated} request(s) marked resolved.")
