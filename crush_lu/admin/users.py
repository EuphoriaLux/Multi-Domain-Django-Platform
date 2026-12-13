"""
User admin classes for Crush.lu Coach Panel.

Includes:
- CrushProfileUserInline
- CrushCoachUserInline
- CrushUserAdmin
"""

from collections import Counter

from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from crush_lu.admin.credits import (
    GoodwillCreditPermissionMixin,
    annotate_credit_balance,
    credit_balance_column,
    issue_goodwill_credit,
)
from crush_lu.models import CrushProfile, CrushCoach, ReturnBlock, UserDataConsent
from crush_lu.services import return_blocks


def ban_status_html(consent):
    """Why an account is shut out of Crush.lu, for the admin pages.

    A member who deleted their own profile carries the same flag as a banned
    one, but leaving is not a ban (they can come back by themselves), so it
    is not shown as one.
    """
    state, text = return_blocks.admin_summary(consent)
    if state == "banned":
        return format_html(
            '<span style="color: red; font-weight: bold;">🚫 {}</span>', text
        )
    if state == "left":
        return format_html(
            '<span style="color: #b45309; font-weight: bold;">🚪 {}</span>', text
        )
    return mark_safe('<span style="color: green;">✅ Not banned</span>')


class UserDataConsentInline(admin.StackedInline):
    """Inline showing UserDataConsent on User detail page"""

    model = UserDataConsent
    can_delete = False
    verbose_name_plural = "Data Consent (GDPR)"
    fields = (
        "powerup_consent_status",
        "crushlu_consent_status",
        "crushlu_ban_status",
        "marketing_consent",
    )
    readonly_fields = (
        "powerup_consent_status",
        "crushlu_consent_status",
        "crushlu_ban_status",
    )
    extra = 0

    def powerup_consent_status(self, obj):
        """Display PowerUp consent with date and IP"""
        if obj.powerup_consent_given:
            date_str = (
                obj.powerup_consent_date.strftime("%Y-%m-%d %H:%M")
                if obj.powerup_consent_date
                else "Unknown"
            )
            ip_str = f" from {obj.powerup_consent_ip}" if obj.powerup_consent_ip else ""
            return format_html(
                '<span style="color: green;">✅ Given on {}{}</span>', date_str, ip_str
            )
        return mark_safe('<span style="color: red;">❌ Not given</span>')

    powerup_consent_status.short_description = "PowerUp Consent (Identity Layer)"

    def crushlu_consent_status(self, obj):
        """Display Crush.lu consent with date and IP"""
        if obj.crushlu_consent_given:
            date_str = (
                obj.crushlu_consent_date.strftime("%Y-%m-%d %H:%M")
                if obj.crushlu_consent_date
                else "Unknown"
            )
            ip_str = f" from {obj.crushlu_consent_ip}" if obj.crushlu_consent_ip else ""
            return format_html(
                '<span style="color: green;">✅ Given on {}{}</span>', date_str, ip_str
            )
        return mark_safe('<span style="color: red;">❌ Not given</span>')

    crushlu_consent_status.short_description = "Crush.lu Consent (Profile Layer)"

    def crushlu_ban_status(self, obj):
        """A ban by the team, or a member who deleted their own profile."""
        return ban_status_html(obj)

    crushlu_ban_status.short_description = "Crush.lu Ban Status"

    def has_add_permission(self, request, obj=None):
        return False


class CrushProfileUserInline(admin.StackedInline):
    """Inline showing CrushProfile on User detail page in coach panel"""

    model = CrushProfile
    can_delete = False
    verbose_name_plural = "Crush.lu Profile"
    fields = (
        "phone_number",
        "gender",
        "location",
        "bio",
        "is_approved",
        "is_active",
        "completion_status",
    )
    readonly_fields = ("is_approved", "is_active", "completion_status")
    extra = 0

    def has_add_permission(self, request, obj=None):
        return False


class CrushCoachUserInline(admin.StackedInline):
    """Inline showing CrushCoach status on User detail page in coach panel"""

    model = CrushCoach
    can_delete = False
    verbose_name_plural = "Coach Status"
    fields = ("bio", "specializations", "is_active", "max_active_reviews")
    readonly_fields = ("is_active",)
    extra = 0

    def has_add_permission(self, request, obj=None):
        return False


class HasCrushProfileFilter(admin.SimpleListFilter):
    """Filter users by whether they have a CrushProfile"""

    title = "Crush Profile Status"
    parameter_name = "has_profile"

    def lookups(self, request, model_admin):
        return (
            ("yes", "✅ Has Profile"),
            ("no", "❌ No Profile (Never Started)"),
        )

    def queryset(self, request, queryset):
        from django.db.models import Exists, OuterRef

        if self.value() == "yes":
            return queryset.filter(
                Exists(CrushProfile.objects.filter(user_id=OuterRef("id")))
            )
        elif self.value() == "no":
            return queryset.filter(
                ~Exists(CrushProfile.objects.filter(user_id=OuterRef("id")))
            )
        return queryset


class BannedUserFilter(admin.SimpleListFilter):
    """Filter users by Crush.lu ban status"""

    title = "Ban Status"
    parameter_name = "banned"

    def lookups(self, request, model_admin):
        return (
            ("banned", "🚫 Banned by the team"),
            ("left", "🚪 Left (deleted their own profile)"),
            ("not_banned", "✅ Not Banned"),
        )

    def queryset(self, request, queryset):
        from django.db.models import Exists, OuterRef

        # Both carry the flag; the reason tells a ban from a member who left.
        shut_out = UserDataConsent.objects.filter(
            user_id=OuterRef("id"), crushlu_banned=True
        )
        if self.value() == "banned":
            return queryset.filter(
                Exists(
                    shut_out.exclude(
                        crushlu_ban_reason__in=return_blocks.SELF_DELETION_REASONS
                    )
                )
            )
        elif self.value() == "left":
            return queryset.filter(
                Exists(
                    shut_out.filter(
                        crushlu_ban_reason__in=return_blocks.SELF_DELETION_REASONS
                    )
                )
            )
        elif self.value() == "not_banned":
            return queryset.filter(
                ~Exists(
                    UserDataConsent.objects.filter(
                        user_id=OuterRef("id"),
                        crushlu_banned=True,
                    )
                )
            )
        return queryset


def ban_users(modeladmin, request, queryset):
    """Admin action to ban selected users from Crush.lu."""
    count = sum(1 for user in queryset if return_blocks.ban(user))
    modeladmin.message_user(request, f"{count} user(s) banned from Crush.lu.")


ban_users.short_description = "🚫 Ban selected users from Crush.lu"


def report_unban(modeladmin, request, results):
    """Say what an unban action did. ``results`` counts ``return_blocks.unban``."""
    unbanned = results["unbanned"]
    if unbanned:
        modeladmin.message_user(
            request, f"{unbanned} user(s) unbanned.", level=messages.SUCCESS
        )
    if results["erased"]:
        modeladmin.message_user(
            request,
            f"Skipped {results['erased']} deleted account(s): the account was "
            "erased, so there is nobody to let back in.",
            level=messages.WARNING,
        )
    if results["deleting"]:
        modeladmin.message_user(
            request,
            f"Skipped {results['deleting']} account(s) whose deletion is not "
            "finished. The member finishes it by logging in; then they can "
            "come back by themselves.",
            level=messages.WARNING,
        )
    if not (unbanned or results["erased"] or results["deleting"]):
        modeladmin.message_user(
            request, "No users to unban (none were banned).", level=messages.WARNING
        )


def unban_users(modeladmin, request, queryset):
    """Admin action to unban selected users.

    Also lets a member back in who deleted their own profile (the same as
    their "come back" button), and drops the fingerprints that would bring a
    ban back after the member deleted their account. Erased accounts and
    unfinished deletions are skipped.
    """
    report_unban(
        modeladmin,
        request,
        Counter(return_blocks.unban(user) for user in queryset),
    )


unban_users.short_description = "✅ Unban selected users"


class CrushUserAdmin(GoodwillCreditPermissionMixin, BaseUserAdmin):
    """
    User admin for Crush.lu coach panel.
    Shows users with their Crush.lu profiles and provides bidirectional navigation.
    """

    inlines = (UserDataConsentInline, CrushProfileUserInline, CrushCoachUserInline)
    actions = [ban_users, unban_users, issue_goodwill_credit]
    list_display = (
        "username",
        "email",
        "first_name",
        "last_name",
        "get_crush_profile_link",
        "get_crush_credit",
        "get_consent_status",
        "is_coach_status",
        "is_active",
        "date_joined",
    )
    list_filter = (HasCrushProfileFilter, BannedUserFilter, "is_active", "date_joined")
    search_fields = ("username", "email", "first_name", "last_name")
    ordering = ("-date_joined",)

    def get_consent_status(self, obj):
        """Display consent status icons"""
        if not hasattr(obj, "data_consent"):
            return mark_safe('<span style="color: red;">❌ No consent record</span>')

        consent = obj.data_consent
        powerup_icon = "✅" if consent.powerup_consent_given else "❌"
        crushlu_icon = "✅" if consent.crushlu_consent_given else "❌"
        ban_icon = "🚫" if consent.crushlu_banned else ""

        return format_html(
            '<span title="PowerUp: {}, Crush.lu: {}">PowerUp:{} Crush:{} {}</span>',
            "Given" if consent.powerup_consent_given else "Not given",
            "Given" if consent.crushlu_consent_given else "Not given",
            powerup_icon,
            crushlu_icon,
            ban_icon,
        )

    get_consent_status.short_description = "📋 Consent"

    def get_crush_profile_link(self, obj):
        """Clickable link to CrushProfile if exists"""
        try:
            profile = obj.crushprofile
            url = reverse("crush_admin:crush_lu_crushprofile_change", args=[profile.pk])
            status = "✅" if profile.is_approved else "⏳"
            return format_html(
                '<a href="{}" style="color: #9B59B6; font-weight: bold;">{} View Profile</a>',
                url,
                status,
            )
        except CrushProfile.DoesNotExist:
            return mark_safe('<span style="color: #999;">No profile</span>')

    get_crush_profile_link.short_description = "💕 Profile"

    def get_queryset(self, request):
        """Annotate the credit balance once for the page, not once per row."""
        return annotate_credit_balance(super().get_queryset(request))

    def get_crush_credit(self, obj):
        """Spendable Crush Credit balance, computed from the ledger."""
        return credit_balance_column(obj)

    get_crush_credit.short_description = "💳 Credit"

    def is_coach_status(self, obj):
        """Check if user is an active Crush.lu coach"""
        try:
            return obj.crushcoach.is_active
        except CrushCoach.DoesNotExist:
            return False

    is_coach_status.boolean = True
    is_coach_status.short_description = "🎓 Coach"

    # Restrict fieldsets to essential user info only
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name", "email")}),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    readonly_fields = ("last_login", "date_joined")

    # Remove permissions fieldset for coaches (they shouldn't manage staff/superuser)
    def get_fieldsets(self, request, obj=None):
        """Hide permissions for non-superusers"""
        fieldsets = super().get_fieldsets(request, obj)
        if not request.user.is_superuser:
            # Filter out the 'Permissions' fieldset
            return [fs for fs in fieldsets if fs[0] != "Permissions"]
        return fieldsets

    def has_module_permission(self, request):
        """Hide User from crush-admin sidebar/index.

        User is registered on crush_admin_site only so that
        autocomplete_fields (Select2 lookups) work — Django requires
        the target model on the same AdminSite.  Individual user
        records are still reachable via direct links from profiles.
        The full user list lives at /admin/auth/user/.
        """
        return False


class UserDataConsentAdmin(admin.ModelAdmin):
    """
    🛡️ GDPR CONSENT AUDIT

    Standalone, filterable list of all consent records for GDPR audits
    (the inline on the User page only shows one record at a time).
    Consents are written by the app at signup/profile creation; this
    admin is read-oriented and records cannot be added manually.
    """

    list_display = (
        "user",
        "powerup_consent_given",
        "crushlu_consent_given",
        "marketing_consent",
        "crushlu_banned",
        "crushlu_consent_date",
        "updated_at",
    )
    list_select_related = ["user"]
    list_filter = (
        "powerup_consent_given",
        "crushlu_consent_given",
        "marketing_consent",
        "crushlu_banned",
        "crushlu_ban_reason",
    )
    search_fields = ("user__username", "user__email")
    # Fully read-only audit surface: consent state is written by the
    # signup/profile flows and bans are managed via the CrushProfileAdmin
    # ban/unban actions — nothing here should be hand-edited.
    readonly_fields = (
        "user",
        "powerup_consent_given",
        "powerup_consent_date",
        "powerup_consent_ip",
        "powerup_terms_version",
        "crushlu_consent_given",
        "crushlu_consent_date",
        "crushlu_consent_ip",
        "crushlu_terms_version",
        "crushlu_banned",
        "crushlu_ban_date",
        "crushlu_ban_reason",
        "marketing_consent",
        "marketing_consent_date",
        "created_at",
        "updated_at",
    )
    date_hierarchy = "created_at"
    list_per_page = 50

    fieldsets = (
        ("User", {"fields": ("user",)}),
        (
            "PowerUp Consent (Identity Layer)",
            {
                "fields": (
                    "powerup_consent_given",
                    "powerup_consent_date",
                    "powerup_consent_ip",
                    "powerup_terms_version",
                )
            },
        ),
        (
            "Crush.lu Consent (Profile Layer)",
            {
                "fields": (
                    "crushlu_consent_given",
                    "crushlu_consent_date",
                    "crushlu_consent_ip",
                    "crushlu_terms_version",
                )
            },
        ),
        (
            "Ban Status",
            {"fields": ("crushlu_banned", "crushlu_ban_date", "crushlu_ban_reason")},
        ),
        ("Marketing", {"fields": ("marketing_consent", "marketing_consent_date")}),
        ("Metadata", {"fields": ("created_at", "updated_at")}),
    )

    def has_add_permission(self, request):
        # Consent records are created by the application, never by hand.
        return False

    def has_delete_permission(self, request, obj=None):
        # Deleting a consent row would erase the GDPR audit trail and the
        # crushlu_banned flag (effectively lifting a ban). Rows are only
        # removed by app-level cascades (e.g. account deletion).
        return False


class ReturnBlockAdmin(admin.ModelAdmin):
    """
    🚷 BANS AND REJECTIONS KEPT AFTER A DELETION

    One row per identifier (login account, verified email address, verified
    phone number, LuxID) of a member the team banned or rejected and who then
    deleted their profile or account. Whoever proves one of them again gets
    the decision back (``services.return_blocks``).

    Only a keyed fingerprint is stored, so nothing can be read back and
    nobody can be listed by name. To find out whether somebody is on record,
    type their complete email address, phone number or LuxID identifier into
    the search box.

    Superusers only, and read-only. The usual ways to lift a decision remove
    these rows by themselves: "Unban selected users" for a ban, verifying the
    member at the door or in crush-admin for a rejection. The action here is
    for the case where the account that came back cannot be found.
    """

    list_display = ("created_at", "block", "identifier", "short_digest", "group")
    list_filter = ("block", "identifier")
    ordering = ("-created_at",)
    date_hierarchy = "created_at"
    list_per_page = 50
    # The box searches by fingerprint, not by this column: see get_search_results.
    search_fields = ("digest",)
    search_help_text = (
        "Type a complete email address, phone number (with country code) or "
        "LuxID identifier. Only fingerprints are stored, so a name or a part "
        "of an address finds nothing."
    )
    readonly_fields = ("created_at", "block", "identifier", "digest", "group")
    actions = ["lift_for_person"]

    @admin.display(description="Fingerprint")
    def short_digest(self, obj):
        return f"{obj.digest[:12]}…"

    def get_search_results(self, request, queryset, search_term):
        if not (search_term or "").strip():
            return queryset, False
        matches = return_blocks.lookup(search_term).values("pk")
        return queryset.filter(pk__in=matches), False

    @admin.action(
        description="Lift for the selected people (removes every fingerprint "
        "of the same person and decision)"
    )
    def lift_for_person(self, request, queryset):
        removed = 0
        for group, block in set(queryset.values_list("group", "block")):
            count, _per_model = ReturnBlock.objects.filter(
                group=group, block=block
            ).delete()
            removed += count
        self.message_user(
            request,
            f"Removed {removed} fingerprint(s). An account that is already "
            "banned or rejected again stays so until you unban or verify it.",
            level=messages.SUCCESS,
        )

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        # Rows are written when a banned or rejected member deletes.
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # One row is never deleted alone: the action removes the whole person.
        return False
