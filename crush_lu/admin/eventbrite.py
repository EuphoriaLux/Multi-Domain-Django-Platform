"""Admin for the Eventbrite seat sync (``crush_lu/services/eventbrite.py``).

Linking a listing is one field: paste the Eventbrite event id into the
"Eventbrite listing" box on the event's admin page. Saving it pushes the
current sale state straight away (when the sync is switched on); the hourly
sweep keeps it in line after that.
"""

from django.contrib import admin
from django.contrib import messages as django_messages
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from crush_lu.models import EventbriteListingSync

_READONLY = (
    "sale_state",
    "last_synced_at",
    "last_attempted_at",
    "last_error",
    "eventbrite_link",
)


def _eventbrite_link(obj):
    if not obj or not obj.eventbrite_event_id:
        return "-"
    return format_html(
        '<a href="{0}" target="_blank" rel="noopener">{0}</a>', obj.public_url
    )


class EventbriteListingSyncInline(admin.StackedInline):
    model = EventbriteListingSync
    extra = 0
    max_num = 1
    can_delete = True
    verbose_name = _("Eventbrite listing")
    verbose_name_plural = _("Eventbrite listing (closes when this event is full)")
    fields = (
        "eventbrite_event_id",
        "ticket_class_ids",
        "is_active",
    ) + _READONLY
    readonly_fields = _READONLY

    @admin.display(description=_("Public page"))
    def eventbrite_link(self, obj):
        return _eventbrite_link(obj)


class EventbriteListingSyncAdmin(admin.ModelAdmin):
    list_display = (
        "event",
        "eventbrite_event_id",
        "is_active",
        "sale_state",
        "last_synced_at",
        "has_error",
    )
    list_filter = ("is_active", "sale_state")
    search_fields = ("eventbrite_event_id", "event__title")
    raw_id_fields = ("event",)
    readonly_fields = _READONLY + ("created_at", "updated_at")
    actions = ["sync_now"]

    @admin.display(description=_("Public page"))
    def eventbrite_link(self, obj):
        return _eventbrite_link(obj)

    @admin.display(boolean=True, description=_("Error"))
    def has_error(self, obj):
        return bool(obj.last_error)

    @admin.action(description=_("Sync to Eventbrite now (open or close tickets)"))
    def sync_now(self, request, queryset):
        from crush_lu.services import eventbrite

        reason = eventbrite.disabled_reason()
        if reason:
            self.message_user(
                request,
                _("Eventbrite sync is off: %(reason)s. Nothing was sent.")
                % {"reason": reason},
                django_messages.WARNING,
            )
            return
        client = eventbrite.EventbriteClient()
        done, failed = 0, 0
        for link in queryset.select_related("event"):
            try:
                eventbrite.sync_listing(link, client=client, force=True)
                done += 1
            except eventbrite.EventbriteError as exc:
                failed += 1
                self.message_user(
                    request,
                    _("Listing %(id)s failed: %(error)s")
                    % {"id": link.eventbrite_event_id, "error": exc},
                    django_messages.ERROR,
                )
        if done:
            self.message_user(
                request,
                _("%(count)d Eventbrite listing(s) synced.") % {"count": done},
                django_messages.SUCCESS,
            )
