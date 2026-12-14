"""Venue/table/menu CRUD for the pilot — Django admin, per spec §6.2.

Registered on `power_up_admin_site` only, matching the crm/onboarding
convention (`power_up/admin.py` imports this module for its side effect of
calling `power_up_admin_site.register(...)`) — not on the default
`admin.site`. (An earlier version of this docstring claimed dual
registration; the registration calls at the bottom of this file never
actually did that, so this was corrected to match the real, intentional
behavior rather than adding a second registration nobody asked for.)
"""

from __future__ import annotations

from django.contrib import admin, messages
from django.urls import reverse

from power_up.admin import power_up_admin_site

from .models import (
    Guest,
    MenuCategory,
    MenuItem,
    Order,
    OrderItem,
    Settlement,
    Table,
    Tab,
    Venue,
)


class TableInline(admin.TabularInline):
    model = Table
    extra = 1
    fields = ("label", "seats", "is_active", "qr_token")
    readonly_fields = ("qr_token",)


class MenuCategoryInline(admin.TabularInline):
    model = MenuCategory
    extra = 1
    fields = ("name", "photo", "sort_order", "is_visible")


class TableAdmin(admin.ModelAdmin):
    list_display = ("label", "venue", "seats", "is_active")
    list_filter = ("venue",)
    readonly_fields = ("qr_token", "tablet_url")
    actions = ["rotate_qr_token", "rotate_tablet_token"]

    @admin.display(description="Tablet start URL")
    def tablet_url(self, obj):
        # The path the table's kiosk tablet is provisioned with (its
        # -StartUrl). Shown as a path: the host is whichever one staff are
        # on (power-up.lu in production, test.power-up.lu on staging).
        if not obj or not obj.tablet_token:
            return "Save the table first."
        return reverse("atmos:tablet_home", args=[obj.tablet_token])

    @admin.action(description="Rotate tablet token (the tablet must be re-provisioned)")
    def rotate_tablet_token(self, request, queryset):
        for table in queryset:
            table.tablet_token = None
            table.save()
        self.message_user(
            request,
            f"Rotated tablet token for {queryset.count()} table(s) — "
            "set the new start URL on their tablets.",
            level=messages.WARNING,
        )

    # Without this, Table.qr_token — blank=False, auto-generated in save()
    # only when empty — is a *required* input on this standalone admin's add
    # form, so the Django ModelForm rejects a blank submission before save()
    # ever runs. Staff could not create a table here without inventing a
    # token themselves, defeating the whole point of the auto-generated,
    # rotatable one. TableInline already had this; the standalone
    # registration didn't.

    def get_readonly_fields(self, request, obj=None):
        # `venue` stays editable on the ADD form (there's nothing to protect
        # yet), but once a table exists, moving it to another venue leaves
        # any open Tab/Guest/Order still pointed at the old venue while a
        # fresh scan resolves the table under the new one — get_or_create()
        # then reuses that stale tab, silently serving the new venue's menu
        # under the old venue's guests/KDS. Editing venue is not a supported
        # operation; deactivate and recreate the table instead.
        if obj is None:
            return self.readonly_fields
        return (*self.readonly_fields, "venue")

    @admin.action(description="Rotate QR token (invalidates the printed sticker)")
    def rotate_qr_token(self, request, queryset):
        # Making qr_token readonly (above) closed the "staff invent a token"
        # problem but also removed the only way to *replace* a leaked or
        # photographed one — Table.save() only auto-generates when the
        # field is empty, so this action has to clear it first, then save,
        # to actually reach that branch.
        for table in queryset:
            table.qr_token = ""
            table.save()
        self.message_user(
            request,
            f"Rotated QR token for {queryset.count()} table(s) — reprint their stickers.",
            level=messages.WARNING,
        )


class VenueAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "service_open", "currency", "created_at")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [TableInline, MenuCategoryInline]
    # `next_order_number` is the monotonic counter _create_order_atomic()
    # increments under a row lock specifically so a deleted order can't
    # cause short_code reuse (see its comment in models.py) — left
    # editable here, any staff with change_venue could reset it backwards
    # and reissue already-printed delivery codes.
    readonly_fields = ("next_order_number",)


class MenuItemInline(admin.TabularInline):
    model = MenuItem
    extra = 1
    fields = ("name", "price", "is_available", "contains_alcohol", "sort_order")


class MenuCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "venue", "photo", "sort_order", "is_visible")
    list_filter = ("venue",)
    inlines = [MenuItemInline]


class MenuItemAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "price", "is_available", "contains_alcohol")
    list_filter = ("category__venue", "is_available", "contains_alcohol")


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = (
        "menu_item",
        "name_snapshot",
        "unit_price_snapshot",
        # A placement-time snapshot, same as the three fields above it —
        # left editable it would let an admin save silently add or remove
        # the KDS/ticket alcohol warning from an order already in flight.
        "contains_alcohol_snapshot",
        "quantity",
        "line_total",
    )
    can_delete = False


class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "short_code",
        "alias_snapshot",
        "venue",
        "status",
        "total_amount",
        "placed_at",
    )
    list_filter = ("venue", "status")
    # `status` is readonly here on purpose: the default ModelAdmin save
    # bypasses Order.transition_to() entirely, so an editable status field
    # let staff perform illegal transitions (e.g. placed -> served,
    # skipping accepted/preparing) or mark an order served without setting
    # served_at — which is exactly the field the KDS's recent-served query
    # filters on, so that order would silently vanish from the board.
    # Real status changes go through the KDS UI, which calls transition_to().
    # The three timestamp fields are transition_to()'s own bookkeeping for
    # `status` — making status readonly but leaving these editable left the
    # same bypass open one field over: a direct edit could clear served_at
    # on a served order (vanishing it from the KDS the same way) or
    # backdate it to fabricate metrics, with no transition validation at all.
    readonly_fields = (
        "id",
        "guest",
        "tab",
        "venue",
        "short_code",
        "alias_snapshot",
        "status",
        "accepted_at",
        "served_at",
        "cancelled_at",
        "total_amount",
        # Another placement-time snapshot, same reasoning as the fields
        # above — editable, it would let an admin save silently rewrite
        # which currency a historical order's total was actually charged in.
        "currency",
        "vignette",
        "vignette_source",
        "placed_at",
    )
    inlines = [OrderItemInline]


class GuestAdmin(admin.ModelAdmin):
    list_display = ("display", "venue", "status", "joined_at")
    list_filter = ("venue", "status")
    # Guest.save() derives venue from tab the same way Tab.save() derives
    # its own venue from table (models.py) — TabAdmin already marks that
    # field readonly with this same reasoning; this admin was missed.
    readonly_fields = ("venue",)

    def get_readonly_fields(self, request, obj=None):
        # `tab` stays editable on the ADD form. Once a guest exists, its
        # cookie, order-status view, and every historical Order.tab/venue
        # already point at the original tab — reassigning it here changes
        # only this Guest row, silently rewriting which table/venue future
        # requests under that cookie resolve to (and letting order_status
        # render a past order's ticket with the new table/currency), while
        # existing Order rows stay on the old one.
        if obj is None:
            return self.readonly_fields
        return (*self.readonly_fields, "tab")


class TabAdmin(admin.ModelAdmin):
    list_display = ("table", "venue", "status", "opened_at")
    list_filter = ("venue", "status")
    # venue is now always derived from table in Tab.save() (models.py) —
    # shown readonly rather than left as a normal editable FK so it doesn't
    # look like a real choice that silently gets overwritten on save.
    readonly_fields = ("venue",)

    def get_readonly_fields(self, request, obj=None):
        # `table` stays editable on the ADD form. Once a tab exists,
        # Tab.save() re-derives `venue` from whatever `table` is submitted,
        # but existing Guest.venue/Order.venue rows created under this tab
        # do NOT move with it — reassigning an active tab's table would
        # invalidate its guests' placement checks (guest.venue no longer
        # matches tab.venue) while historical orders show the new table on
        # what is still, for KDS purposes, the old venue.
        if obj is None:
            return self.readonly_fields
        return (*self.readonly_fields, "table")


class SettlementAdmin(admin.ModelAdmin):
    """Read-only record of how each tab was closed from its tablet."""

    list_display = (
        "tab",
        "venue",
        "method",
        "amount",
        "currency",
        "is_demo",
        "created_at",
    )
    list_filter = ("venue", "method", "is_demo")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# Only power_up_admin_site, matching crm/onboarding — not the default
# admin.site (see power_up/admin.py's import-for-side-effect convention).
power_up_admin_site.register(Venue, VenueAdmin)
power_up_admin_site.register(Table, TableAdmin)
power_up_admin_site.register(MenuCategory, MenuCategoryAdmin)
power_up_admin_site.register(MenuItem, MenuItemAdmin)
power_up_admin_site.register(Tab, TabAdmin)
power_up_admin_site.register(Guest, GuestAdmin)
power_up_admin_site.register(Order, OrderAdmin)
power_up_admin_site.register(Settlement, SettlementAdmin)
