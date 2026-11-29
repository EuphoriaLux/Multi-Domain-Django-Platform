"""Coach Panel admin for coaching offers (/coaching/).

Staff create offers here, one coach at a time (Tom, 2026-11-29). An offer
goes live on the Coaching page once "Is active" is ticked and
COACHING_OFFERS_ENABLED is on; staff see the page with the switch off.
"""

from django.contrib import admin
from modeltranslation.admin import TranslationAdmin

from azureproject.admin_translation_mixin import AutoTranslateMixin


class CoachingOfferAdmin(AutoTranslateMixin, TranslationAdmin):
    list_display = (
        "title",
        "coach",
        "format",
        "duration_minutes",
        "price",
        "coach_share_percent",
        "is_active",
        "sort_order",
    )
    list_editable = ("is_active", "sort_order")
    list_filter = ("is_active", "format", "coach")
    search_fields = (
        "title",
        "description",
        "coach__user__first_name",
        "coach__user__username",
    )
    autocomplete_fields = ["coach"]
    readonly_fields = ("coach_share_amount", "created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("coach", "title", "description")}),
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

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("coach__user")
