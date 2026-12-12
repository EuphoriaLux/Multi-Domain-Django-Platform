"""Admin for the default banner of each event type."""

from django.contrib import admin, messages
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext


class EventTypeBannerAdmin(admin.ModelAdmin):
    list_display = (
        "event_type",
        "banner_preview",
        "upcoming_without_banner",
        "updated_at",
    )
    fields = ("event_type", "image", "banner_preview")
    readonly_fields = ("banner_preview",)
    actions = ["fill_upcoming_events"]

    @admin.display(description=_("Preview"))
    def banner_preview(self, obj):
        if not obj or not obj.image:
            return "—"
        return format_html(
            '<img src="{}" alt="" style="height:60px;width:120px;'
            'object-fit:cover;border-radius:6px;">',
            obj.image.url,
        )

    @admin.display(description=_("Upcoming events without banner"))
    def upcoming_without_banner(self, obj):
        return obj.events_missing_banner().count()

    def _report_filled(self, request, filled):
        if filled:
            self.message_user(
                request,
                ngettext(
                    "%(count)d upcoming event without a banner now uses it.",
                    "%(count)d upcoming events without a banner now use it.",
                    filled,
                )
                % {"count": filled},
                messages.SUCCESS,
            )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # Saving a default fills the upcoming events of its type that are
        # still bannerless, so drafts created before the default existed
        # pick it up too. Events with their own banner are never touched.
        self._report_filled(request, obj.fill_missing_events())

    @admin.action(description=_("Use on upcoming events of this type without a banner"))
    def fill_upcoming_events(self, request, queryset):
        filled = sum(banner.fill_missing_events() for banner in queryset)
        if not filled:
            self.message_user(
                request, _("Every upcoming event of these types already has a banner.")
            )
        self._report_filled(request, filled)
