"""Admin registration for Restophone on ``power_up_admin_site``."""

from __future__ import annotations

from django.contrib import admin, messages

from power_up.admin import power_up_admin_site

from .models import (
    RestophoneAlert,
    RestophoneCall,
    RestophoneTable,
    RestophoneVenue,
)


class RestophoneTableInline(admin.TabularInline):
    model = RestophoneTable
    extra = 1
    fields = (
        "number",
        "label",
        "is_active",
        "dnd_enabled",
        "is_blocked",
        "device_token",
    )
    readonly_fields = ("device_token",)


class RestophoneVenueAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "branding", "language", "is_live", "updated_at")
    list_filter = ("branding", "language", "is_live")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [RestophoneTableInline]


class RestophoneTableAdmin(admin.ModelAdmin):
    list_display = (
        "label",
        "venue",
        "number",
        "is_active",
        "dnd_enabled",
        "is_blocked",
        "battery_pct",
        "handset_connected",
        "last_seen_at",
    )
    list_filter = ("venue", "is_active", "is_blocked", "dnd_enabled")
    readonly_fields = (
        "device_token",
        "last_seen_at",
        "battery_pct",
        "is_charging",
        "handset_connected",
        "handset_name",
    )
    actions = ["rotate_device_token"]

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return self.readonly_fields
        return (*self.readonly_fields, "venue")

    @admin.action(description="Rotate device token (revokes old kiosk tablet URL)")
    def rotate_device_token(self, request, queryset):
        for table in queryset:
            table.rotate_token()
        self.message_user(
            request,
            f"Rotated device token for {queryset.count()} table(s).",
            messages.SUCCESS,
        )


class RestophoneCallAdmin(admin.ModelAdmin):
    list_display = (
        "venue",
        "caller_table",
        "callee_table",
        "status",
        "started_at",
        "answered_at",
        "ended_at",
    )
    list_filter = ("venue", "status")
    readonly_fields = ("started_at",)


class RestophoneAlertAdmin(admin.ModelAdmin):
    list_display = (
        "venue",
        "from_table",
        "reported_table",
        "note",
        "resolved",
        "created_at",
    )
    list_filter = ("venue", "resolved")
    readonly_fields = ("created_at",)


power_up_admin_site.register(RestophoneVenue, RestophoneVenueAdmin)
power_up_admin_site.register(RestophoneTable, RestophoneTableAdmin)
power_up_admin_site.register(RestophoneCall, RestophoneCallAdmin)
power_up_admin_site.register(RestophoneAlert, RestophoneAlertAdmin)
