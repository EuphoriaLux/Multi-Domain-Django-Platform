"""Coach Panel admin for coaching offers (/coaching/).

Staff create offers here and pick the coaches who give each one (Tom,
2026-11-29/30); coaches can also tick their offers in Coach Settings. An offer
goes live on the Coaching page once "Is active" is ticked and
COACHING_OFFERS_ENABLED is on; staff see the page with the switch off.
"""

from django.contrib import admin
from modeltranslation.admin import TranslationAdmin

from azureproject.admin_translation_mixin import AutoTranslateMixin


class CoachingOfferAdmin(AutoTranslateMixin, TranslationAdmin):
    list_display = (
        "title",
        "coach_names",
        "format",
        "duration_minutes",
        "price",
        "coach_share_percent",
        "is_active",
        "sort_order",
    )
    list_editable = ("is_active", "sort_order")
    list_filter = ("is_active", "format", "coaches")
    search_fields = (
        "title",
        "description",
        "coaches__user__first_name",
        "coaches__user__username",
    )
    filter_horizontal = ("coaches",)
    readonly_fields = ("coach_share_amount", "created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("title", "description", "coaches")}),
        ("Session", {"fields": ("format", "duration_minutes")}),
        (
            "Price",
            {
                "fields": ("price", "coach_share_percent", "coach_share_amount"),
                "description": "Price in euros, VAT included. 0 makes the session free.",
            },
        ),
        ("Visibility", {"fields": ("is_active", "sort_order")}),
        ("Record", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="Coach share (EUR per session)")
    def coach_share_amount(self, obj):
        if obj is None or obj.pk is None:
            return "-"
        return obj.coach_share_amount

    @admin.display(description="Coaches")
    def coach_names(self, obj):
        return (
            ", ".join(c.user.first_name or c.user.username for c in obj.coaches.all())
            or "-"
        )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("coaches__user")
