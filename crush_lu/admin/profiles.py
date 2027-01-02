"""
Profile-related admin classes for Crush.lu Coach Panel.

Includes:
- CrushCoachAdmin
- CrushProfileAdmin
- ProfileSubmissionAdmin
- CoachSessionAdmin
"""

import logging
from collections import Counter

from django import forms
from django.contrib import admin
from django.contrib import messages as django_messages
from django.db import transaction
from django.db.models import Prefetch, Count, Q, F
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from datetime import timedelta
from modeltranslation.admin import TranslationAdmin

from azureproject.admin_translation_mixin import AutoTranslateMixin

from crush_lu.services import return_blocks
from crush_lu.services.profile_verification import (
    claim_profile_verification,
    is_underage,
    luxid_birth_date,
    reject_door_verification,
    says_under_18,
    transition_unverified_profile,
)
from crush_lu.models import (
    CrushCoach,
    CrushProfile,
    PremiumPaymentRecoveryCase,
    ProfilePhotoReviewState,
    PublishedProfilePhoto,
    ProfileSubmission,
    EventRegistration,
    EventConnection,
    SpecialUserExperience,
    JourneyConfiguration,
    JourneyProgress,
    ReferralCode,
    ReferralAttribution,
)
from crush_lu.notification_service import (
    notify_profile_approved,
    notify_profile_rejected,
    notify_profile_revision,
)
from crush_lu.admin.credits import (
    GoodwillCreditPermissionMixin,
    issue_goodwill_credit,
)
from .filters import (
    ReviewTimeFilter,
    SubmissionWorkflowFilter,
    CoachAssignmentFilter,
    PhoneVerificationFilter,
    AgeRangeFilter,
    LastLoginFilter,
    DaysSinceSignupFilter,
    DaysPendingApprovalFilter,
    ProfileCompletenessFilter,
    EventParticipationFilter,
    DoorBookingFilter,
    LuxIDLinkedFilter,
    AttendedEventFilter,
    # New production-informed filters
    EmailVerificationStatusFilter,
    PrivacySettingsFilter,
    ProfileSubmissionDetailFilter,
    ConnectionActivityFilter,
)
from .users import ban_status_html, report_unban
from .verification_queues import in_legacy_review_state, never_submitted_profiles

logger = logging.getLogger(__name__)


#: States an administrator may approve a profile from. "rejected" is on the
#: list on purpose: lifting a rejection is reserved for the door and for
#: administrators (Tom, 2026-12-13).
ADMIN_APPROVE_FROM = ("incomplete", "pending", "rejected")


def _admin_approve_profile(profile, now):
    """Approve ``profile`` from crush-admin. True when this call verified it.

    The shared conditional claim every other verification path uses. The
    actions used to write the fields themselves, which re-stamped
    ``approved_at`` on members who were already verified (ending their
    Connect real-person badge and video admission, both pinned to that
    timestamp) and kept whatever method an earlier, since-revoked
    verification had left behind. An already verified profile is left
    exactly as it is; a new approval is recorded as "admin".
    """
    if not claim_profile_verification(
        profile, method="admin", approved_at=now, claim_from=ADMIN_APPROVE_FROM
    ):
        return False
    _resync_profile_contact(profile)
    return True


def _admin_revoke_profile(profile, target_status):
    """Take a profile out of "verified"/"pending" from crush-admin.

    Goes through the same helpers as the coach paths, so the approval date,
    the method, the photo attestation, the door evidence and the video
    admission all go with the status instead of surviving the rejection.
    """
    was_rejected = profile.verification_status == "rejected"
    if target_status == "rejected":
        changed = reject_door_verification(profile, target_status="rejected")
    else:
        changed = transition_unverified_profile(profile, target_status=target_status)
    if changed:
        _resync_profile_contact(profile)
        if was_rejected and target_status != "rejected":
            _lift_overruled_rejection(profile)
    return changed


def _lift_overruled_rejection(profile):
    """An administrator took a profile out of "rejected" (decision D6).

    A member the team rejected, who deleted their account and came back, is
    rejected again wherever they are recognised (``services.return_blocks``).
    Once an administrator overrules that, what was kept to recognise them
    goes too, or their next sign-in would quietly put the rejection back.
    """
    return_blocks.lift(profile.user, return_blocks.REJECTED)


def _warn_about_skipped_minors(request, count):
    """Say why an approve action left profiles out: under 18 on file."""
    if count:
        django_messages.warning(
            request,
            _(
                "Skipped %(count)s profile(s): the date of birth (typed, or "
                "the one LuxID holds) says under 18."
            )
            % {"count": count},
        )


def _resync_profile_contact(profile):
    """The shared helpers write with QuerySet.update(), which skips post_save:
    re-run the Outlook contact sync a full save used to trigger."""
    try:
        from crush_lu.signals import sync_profile_to_outlook

        sync_profile_to_outlook(
            sender=CrushProfile, instance=profile, created=False, update_fields=None
        )
    except Exception:
        logger.exception("Outlook sync failed for profile %s", profile.pk)


def _apply_coach_staff_status(coach_ids):
    """Grant or revoke staff status for coaches changed by ``queryset.update()``.

    ``manage_coach_staff_status`` only runs on save. The bulk actions below
    update in one query, so a coach deactivated there kept ``is_staff``: still
    able to open crush-admin, and still skipping the Connect gates staff skip.
    """
    from crush_lu.signals import manage_coach_staff_status

    for coach in CrushCoach.objects.filter(pk__in=coach_ids).select_related("user"):
        manage_coach_staff_status(sender=CrushCoach, instance=coach, created=False)


def _warn_about_premium_members(request, coach_ids):
    """Tell the administrator which deactivated coaches still have Premium members.

    A Premium member is handled by the coach they chose. Once that coach is
    deactivated any coach may verify the member
    (``CrushProfile.premium_coach_lock``), but the member still has no coach
    who can deliver the Premium service, and nothing else points that out.
    """
    from crush_lu.models import PremiumMembership
    from crush_lu.services.premium_billing import entitled_q

    premium_user_ids = PremiumMembership.objects.filter(entitled_q()).values("user_id")
    for coach in CrushCoach.objects.filter(
        pk__in=coach_ids, is_active=False
    ).select_related("user"):
        count = CrushProfile.objects.filter(
            assigned_coach=coach, user_id__in=premium_user_ids
        ).count()
        if count:
            django_messages.warning(
                request,
                _(
                    "%(coach)s still has %(count)s Premium member(s). Any coach "
                    "can verify them from now on, but they have no active "
                    "coach: assign them a new one in Crush profiles."
                )
                % {
                    "coach": coach.user.get_full_name() or coach.user.username,
                    "count": count,
                },
            )


def _assigned_event_ids(coach_queryset):
    """Event IDs whose visible coach list a change to these coaches would alter."""
    from crush_lu.models import MeetupEvent
    from crush_lu.services.google_indexing import INDEXABLE_EVENT_FILTERS

    return list(
        MeetupEvent.objects.filter(
            coaches__in=coach_queryset, **INDEXABLE_EVENT_FILTERS
        )
        .values_list("pk", flat=True)
        .distinct()
    )


def _notify_google_indexing_for_coaches(event_ids):
    """Ping Google for events whose performer list changed with a coach's state.

    ``event_detail`` filters coaches on ``is_active=True`` before rendering the
    coach list and the schema.org ``performer`` entries, so flipping that flag
    changes indexed content — but these admin actions go through
    ``queryset.update()``, which fires no signals at all.
    """
    ids = list(dict.fromkeys(event_ids))
    if not ids:
        return

    try:
        from crush_lu.models import MeetupEvent
        from crush_lu.services.google_indexing import notify_events_indexing

        notify_events_indexing(
            MeetupEvent.objects.filter(pk__in=ids),
            action="URL_UPDATED",
            max_budget_seconds=12.0,
        )
    except Exception:
        logger.exception(
            "Error sending Google indexing notifications for %d coach event(s)",
            len(ids),
        )


class CrushCoachAdmin(AutoTranslateMixin, TranslationAdmin):
    list_display = (
        "get_user_link",
        "get_email",
        "get_photo_preview",
        "microsoft_account",
        "specializations",
        "get_spoken_languages",
        "is_active",
        "max_active_reviews",
        "accepting_premium",
        "created_at",
        "has_dating_profile",
    )
    list_editable = ("microsoft_account", "accepting_premium")
    list_filter = ("is_active", "accepting_premium", "created_at")
    search_fields = (
        "user__username",
        "user__email",
        "user__first_name",
        "user__last_name",
    )
    autocomplete_fields = ["user"]
    readonly_fields = ("created_at", "get_photo_preview")

    def get_readonly_fields(self, request, obj=None):
        """Only people who manage the Crush.lu accounts decide who may post."""
        from hub.permissions import can_manage_social

        fields = super().get_readonly_fields(request, obj)
        return fields if can_manage_social(request.user) else (*fields, "posting_right")

    actions = [
        "deactivate_coach_allow_dating",
        "deactivate_coaches",
        "activate_coaches",
        "send_photo_to_microsoft",
    ]
    fieldsets = (
        (
            "Coach Information",
            {
                "fields": (
                    "user",
                    "bio",
                    "specializations",
                    "spoken_languages",
                    "phone_number",
                    "whatsapp_phone_number_id",
                )
            },
        ),
        (
            "Photo",
            {
                "fields": ("photo", "get_photo_preview", "microsoft_account"),
                "description": _("Upload a profile photo for this coach"),
            },
        ),
        (
            "Settings",
            {
                "fields": (
                    "is_active",
                    "max_active_reviews",
                    "accepting_premium",
                    "max_premium_members",
                    "posting_right",
                )
            },
        ),
        (
            "Hybrid Review System",
            {
                "fields": (
                    "hybrid_features_enabled",
                    "working_mode",
                    "availability_windows",
                    "is_away",
                    "away_until",
                ),
                "classes": ("collapse",),
                "description": _(
                    "Per-coach settings for the Hybrid Coach Review System. "
                    "hybrid_features_enabled must be on AND "
                    "settings.HYBRID_COACH_SYSTEM_ENABLED must be true for the "
                    "new pipeline to route submissions here."
                ),
            },
        ),
        ("Metadata", {"fields": ("created_at",), "classes": ("collapse",)}),
    )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and "is_active" in form.changed_data and not obj.is_active:
            _warn_about_premium_members(request, [obj.pk])

    @admin.action(description="Send photo to Microsoft 365 now", permissions=["change"])
    def send_photo_to_microsoft(self, request, queryset):
        """Upload the selected coaches' photos again and say how each one went."""
        from crush_lu.services import coach_microsoft_photo as sync
        from crush_lu.services.graph_contacts import (
            INTERACTIVE_RETRY_SLEEP_TOTAL,
            GraphContactsService,
            is_sync_enabled,
        )

        if not is_sync_enabled():
            self.message_user(
                request,
                "Microsoft sync is turned off in this environment.",
                django_messages.WARNING,
            )
            return
        service = GraphContactsService(retry_budget=INTERACTIVE_RETRY_SLEEP_TOTAL)
        for coach in queryset.select_related("user"):
            outcome, reason = sync.sync_coach_photo(coach, service=service, force=True)
            done = outcome == sync.UPLOADED
            self.message_user(
                request,
                f"{coach}: {outcome}" + (f" ({reason})" if reason else ""),
                django_messages.SUCCESS if done else django_messages.WARNING,
            )

    def get_user_link(self, obj):
        """Display coach's full name (or username) with active status"""
        status = "🟢" if obj.is_active else "🔴"
        full_name = obj.user.get_full_name()
        if full_name:
            return format_html(
                '<strong>{}</strong> <span style="color: #888; font-size: 11px;">({})</span> {}',
                full_name,
                obj.user.username,
                status,
            )
        return format_html("<strong>{}</strong> {}", obj.user.username, status)

    get_user_link.short_description = _("User")
    get_user_link.admin_order_field = "user__username"

    def get_email(self, obj):
        """Display coach's email address"""
        return obj.user.email

    get_email.short_description = _("Email")
    get_email.admin_order_field = "user__email"

    def has_dating_profile(self, obj):
        """Check if this coach also has a dating profile"""
        return hasattr(obj.user, "crushprofile")

    has_dating_profile.boolean = True
    has_dating_profile.short_description = _("Has Dating Profile")

    def get_photo_preview(self, obj):
        """Display coach photo thumbnail"""
        if obj.photo:
            return format_html(
                '<img src="{}" style="width: 50px; height: 50px; border-radius: 50%; object-fit: cover;" />',
                obj.photo.url,
            )
        return mark_safe('<span style="color: #999;">No photo</span>')

    get_photo_preview.short_description = _("Photo")

    def get_spoken_languages(self, obj):
        """Display spoken languages as comma-separated labels"""
        lang_map = dict(CrushProfile.EVENT_LANGUAGE_CHOICES)
        langs = obj.spoken_languages or []
        return ", ".join(str(lang_map.get(code, code)) for code in langs) or "-"

    get_spoken_languages.short_description = _("Languages")

    @admin.action(description=_("Deactivate coach role (allows them to date)"))
    def deactivate_coach_allow_dating(self, request, queryset):
        """Deactivate coach so they can create/use dating profile"""
        assigned_event_ids = _assigned_event_ids(queryset)
        coach_ids = list(queryset.values_list("pk", flat=True))
        deactivated = queryset.update(is_active=False)
        _apply_coach_staff_status(coach_ids)
        _warn_about_premium_members(request, coach_ids)
        _notify_google_indexing_for_coaches(assigned_event_ids)
        django_messages.success(
            request,
            _(
                "Deactivated %(count)s coach(es). They can now create/use dating profiles."
            )
            % {"count": deactivated},
        )

    @admin.action(description=_("Deactivate selected coaches"))
    def deactivate_coaches(self, request, queryset):
        assigned_event_ids = _assigned_event_ids(queryset)
        coach_ids = list(queryset.values_list("pk", flat=True))
        updated = queryset.update(is_active=False)
        _apply_coach_staff_status(coach_ids)
        _warn_about_premium_members(request, coach_ids)
        _notify_google_indexing_for_coaches(assigned_event_ids)
        django_messages.success(
            request, _("Deactivated %(count)s coach(es)") % {"count": updated}
        )

    @admin.action(description=_("Activate selected coaches"))
    def activate_coaches(self, request, queryset):
        assigned_event_ids = _assigned_event_ids(queryset)
        coach_ids = list(queryset.values_list("pk", flat=True))
        updated = queryset.update(is_active=True)
        _apply_coach_staff_status(coach_ids)
        _notify_google_indexing_for_coaches(assigned_event_ids)
        django_messages.success(
            request, _("Activated %(count)s coach(es)") % {"count": updated}
        )

    def get_queryset(self, request):
        """Optimize queries with select_related for user FK"""
        qs = super().get_queryset(request)
        return qs.select_related("user")


class ProfileSubmissionAdminForm(forms.ModelForm):
    """Keeps the terminal "expired" state out of direct status edits — both
    the change form and the changelist's list_editable select. Expiring must
    go through the bulk_expire_to_self_serve action, which applies the
    safety guards and writes the audit entry. The transition is locked in
    BOTH directions: non-expired rows can't be set to expired here, and
    expired rows can't be reactivated (select shows only "expired", so the
    row stays displayable and re-savable unchanged). The recovery path for
    an expired user is their own resubmission, which creates a fresh row."""

    class Meta:
        model = ProfileSubmission
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        status_field = self.fields.get("status")
        if status_field is not None:
            if self.instance.status == "expired":
                status_field.choices = [
                    (value, label)
                    for value, label in status_field.choices
                    if value == "expired"
                ]
            else:
                status_field.choices = [
                    (value, label)
                    for value, label in status_field.choices
                    if value != "expired"
                ]

    def clean_status(self):
        status = self.cleaned_data.get("status")
        if status == "expired" and self.instance.status != "expired":
            raise forms.ValidationError(
                _(
                    'Use the "Expire to self-serve" bulk action instead: it '
                    "applies the safety guards (paused, completed or booked "
                    "screening calls) and records the audit entry."
                )
            )
        if self.instance.status == "expired" and status != "expired":
            raise forms.ValidationError(
                _(
                    "Expired submissions cannot be reactivated here — the "
                    "member re-enters review by resubmitting, which creates "
                    "a fresh submission with its own audit trail."
                )
            )
        return status

    def save(self, commit=True):
        # Setting "revision" by hand counts a round, like the coach review
        # and the bulk action: "Resubmitted After Revision" reads it. This
        # form backs the change form, the list's status column and the
        # profile page's inline.
        if (
            self.instance.pk
            and "status" in self.changed_data
            and self.instance.status == "revision"
        ):
            self.instance.revision_round = (self.instance.revision_round or 0) + 1
        return super().save(commit=commit)


class ProfileSubmissionProfileInline(admin.TabularInline):
    """Show profile submission/review history"""

    model = ProfileSubmission
    # Same guarded form as ProfileSubmissionAdmin: the inline renders an
    # editable status select too, and must not offer/accept transitions
    # into or out of "expired" either.
    form = ProfileSubmissionAdminForm
    extra = 0
    fields = ("coach", "status", "review_call_completed", "submitted_at", "reviewed_at")
    readonly_fields = ("submitted_at", "reviewed_at")
    can_delete = False
    show_change_link = True
    verbose_name = "Review Submission"
    verbose_name_plural = "Review History"


class CrushProfileAdminForm(forms.ModelForm):
    """Admin form for ``CrushProfile`` that enforces the Event Identity rules.

    ``CrushProfileAdmin`` exposes ``interests_new`` via ``filter_horizontal``
    and ``ask_me_about`` as a raw JSON field; the default admin form caps
    neither, so staff could save 9+ interests, or conversation starters that are
    duplicated, non-existent, or outside ``interests_new`` — states
    ``CrushProfileEventIdentityForm`` later rejects on the member's next save,
    forcing them to trim selections they never made. Mirror the member form's
    validators here so those states can't be created in the first place.
    """

    MAX_INTERESTS = 8
    MAX_ASK_ME_ABOUT = 3
    # Mirrors CrushProfileForm.MAX_TRAITS_PER_CATEGORY — the member wizard
    # rejects >5 per category, and compute_quality_score divides by 5, so an
    # admin override here would silently produce component scores above 1.
    MAX_TRAITS_PER_CATEGORY = 5

    class Meta:
        model = CrushProfile
        fields = "__all__"

    def clean_interests_new(self):
        interests = self.cleaned_data.get("interests_new")
        if interests is not None and len(interests) > self.MAX_INTERESTS:
            raise forms.ValidationError(
                _("Select at most %(max)d interests (Event Identity cap).")
                % {"max": self.MAX_INTERESTS}
            )
        return interests

    def clean_ask_me_about(self):
        raw = self.cleaned_data.get("ask_me_about")
        if not raw:
            return []
        if not isinstance(raw, list):
            raise forms.ValidationError(_("Invalid conversation-starter selection."))
        try:
            ids = [int(x) for x in raw]
        except (TypeError, ValueError):
            raise forms.ValidationError(_("Invalid conversation-starter selection."))
        if len(set(ids)) != len(ids):
            raise forms.ValidationError(_("Conversation starters must be distinct."))
        if len(ids) > self.MAX_ASK_ME_ABOUT:
            raise forms.ValidationError(
                _("Select at most %(max)d conversation starters.")
                % {"max": self.MAX_ASK_ME_ABOUT}
            )
        return ids

    def clean_event_languages(self):
        # The model field is a JSONField; the default admin widget accepts any
        # valid JSON, so a scalar (e.g. 1) would pass here and later break
        # MeetupEvent.user_meets_language_requirement (set(user_languages)).
        # Mirror CrushProfileForm.clean_event_languages: enforce list-of-codes.
        languages = self.cleaned_data.get("event_languages", [])
        if languages is None:
            return []
        if not isinstance(languages, list):
            raise forms.ValidationError(_("Event languages must be a list."))
        valid_codes = [code for code, _ in CrushProfile.EVENT_LANGUAGE_CHOICES]
        for lang in languages:
            if lang not in valid_codes:
                raise forms.ValidationError(
                    _("Invalid language selection: %(lang)s"),
                    params={"lang": lang},
                )
        return list(languages)

    def clean(self):
        cleaned = super().clean()
        interests = cleaned.get("interests_new")
        ask = cleaned.get("ask_me_about") or []
        # Same subset rule as the member form: skip when interests_new itself
        # failed validation (it is None then, not an empty queryset).
        if ask and interests is not None:
            selected_ids = {interest.pk for interest in interests}
            if not set(ask).issubset(selected_ids):
                self.add_error(
                    "ask_me_about",
                    _("“Ask me about” items must be among the selected " "interests."),
                )
        # qualities / defects / sought_qualities are now exposed via
        # filter_horizontal with no default cap — enforce the member-side
        # limit of 5 per category so admin edits can't create states the
        # member form rejects (and that skew compute_quality_score).
        for field in ("qualities", "defects", "sought_qualities"):
            value = cleaned.get(field)
            if value is not None and len(value) > self.MAX_TRAITS_PER_CATEGORY:
                self.add_error(
                    field,
                    _("Select at most %(max)d.")
                    % {"max": self.MAX_TRAITS_PER_CATEGORY},
                )
        self._refuse_approving_a_minor(cleaned)
        return cleaned

    def _refuse_approving_a_minor(self, cleaned):
        """Nobody under 18 is verified, from this form either.

        Every other verification path asks ``is_underage``; this form writes
        the fields itself. Only a new approval is checked: one that already
        stands is not this save's decision. The changed field decides, the
        status first, as in ``CrushProfileAdmin._reconcile_verification_fields``.
        """
        changed = set(self.changed_data)
        if "verification_status" in changed:
            approves = cleaned.get("verification_status") == "verified"
        elif "is_approved" in changed:
            approves = bool(cleaned.get("is_approved"))
        else:
            return
        profile = self.instance
        if not approves or (profile.pk and profile.verification_status == "verified"):
            return
        under_18 = says_under_18(cleaned.get("date_of_birth")) or (
            profile.pk and says_under_18(luxid_birth_date(profile.user))
        )
        if under_18:
            self.add_error(
                None,
                _(
                    "This member's date of birth (typed, or the one LuxID "
                    "holds) says they are under 18. Crush.lu is for adults "
                    "only, so the profile cannot be approved."
                ),
            )


class CrushProfileAdmin(GoodwillCreditPermissionMixin, admin.ModelAdmin):
    form = CrushProfileAdminForm
    # Kept to the 11 highest-signal columns so the changelist stays fast and
    # scannable. Everything removed is still one click away: location via
    # search, verification_method / is_active / language via list_filter,
    # consent / referrals / outlook sync in the detail fieldsets.
    list_display = (
        "get_user_link",
        "get_photo_preview",
        "get_email",
        "age",
        "gender",
        "verification_status",
        "verification_method",
        "phone_verified_icon",
        "get_assigned_coach",
        "is_approved",
        "created_at",
    )

    def save_model(self, request, obj, form, change):
        """
        Override save_model to allow phone verification field changes in admin.
        This bypasses the model's protection to allow manual corrections for testing.
        """
        if change:
            # Get the old instance to check if we're modifying phone verification fields
            old_instance = CrushProfile.objects.get(pk=obj.pk)

            # Check if any phone-related fields are being changed
            phone_fields_changed = any(
                field in form.changed_data
                for field in [
                    "phone_number",
                    "phone_verified",
                    "phone_verified_at",
                    "phone_verification_uid",
                ]
            )

            if old_instance.phone_verified and phone_fields_changed:
                # Admin is explicitly changing phone fields - bypass model protection
                # Save directly to database without triggering model's save() override.
                # Filter to concrete, non-M2M fields: update_fields rejects M2M names
                # (ValueError), and since we exposed qualities/defects/sought_qualities
                # via filter_horizontal those names can appear in changed_data when a
                # trait edit lands in the same submit as a phone correction.
                concrete_fields = {
                    f.name
                    for f in CrushProfile._meta.get_fields()
                    if f.concrete and not f.many_to_many
                }
                safe_update_fields = [
                    name for name in form.changed_data if name in concrete_fields
                ]
                with transaction.atomic():
                    super(CrushProfile, obj).save(update_fields=safe_update_fields)
                    # This path skips CrushProfile.save(): end both the badge
                    # and video admission in the de-verification transaction.
                    if "verification_status" in safe_update_fields:
                        obj.end_real_person_badge_if_deverified(
                            old_instance.verification_status == "verified"
                        )
                self._lift_rejection_if_overruled(obj, old_instance)
                return

            self._reconcile_verification_fields(obj, form, old_instance)

        # Normal save for all other cases
        super().save_model(request, obj, form, change)
        if change:
            self._lift_rejection_if_overruled(obj, old_instance)

    @staticmethod
    def _lift_rejection_if_overruled(obj, old_instance):
        """The form moved the profile out of "rejected": see the helper."""
        if (
            old_instance.verification_status == "rejected"
            and obj.verification_status != "rejected"
        ):
            _lift_overruled_rejection(obj)

    @staticmethod
    def _reconcile_verification_fields(obj, form, old_instance):
        """Keep "Verification status" and "Approved" telling one story.

        The form shows both, and the model only syncs one direction (approved
        forces "verified"). So changing the status of a verified member while
        the box stayed ticked was silently undone, and unticking the box
        alone left a profile "verified" but not approved, which half the
        code reads as verified and the other half does not.

        The field the administrator changed wins; the status wins when both
        changed. A new approval gets its date and the "admin" method here,
        because ``approved_at`` is read-only on the form. Leaving "verified"
        goes through the shared helper, so the date, the method, the photo
        attestation and the door evidence go with it.
        """
        changed = set(form.changed_data)
        if not changed & {"verification_status", "is_approved"}:
            return
        if "verification_status" in changed:
            obj.is_approved = obj.verification_status == "verified"
        elif obj.is_approved:
            obj.verification_status = "verified"
        elif obj.verification_status == "verified":
            obj.verification_status = "pending"

        was_verified = old_instance.verification_status == "verified"
        is_verified = obj.verification_status == "verified"
        if is_verified and not was_verified:
            obj.approved_at = timezone.now()
            if "verification_method" not in changed or not obj.verification_method:
                obj.verification_method = "admin"
        elif was_verified and not is_verified:
            target_status = obj.verification_status
            if not reject_door_verification(
                obj, target_status=target_status, revert_from=("verified",)
            ):
                # Someone else moved the row meanwhile; keep what the
                # administrator asked for without the stale approval fields.
                obj.is_approved = False
                obj.approved_at = None
                obj.verification_method = ""
            # The helper wrote with a queryset update, so CrushProfile.save()
            # no longer sees this as a de-verification: end the Connect
            # real-person badge and the video admission here.
            obj.end_real_person_badge_if_deverified(True)

    list_filter = (
        # Verification & Status
        "verification_status",
        "verification_method",
        LuxIDLinkedFilter,
        AttendedEventFilter,
        "is_approved",
        "is_active",
        DoorBookingFilter,  # Action Center: pending, booked vs not booked
        # NEW: Email & Privacy Filters (Production-Informed Priorities)
        EmailVerificationStatusFilter,  # Priority 1: 58% unverified
        PrivacySettingsFilter,  # Priority 2: 95% name privacy
        # User Verification
        PhoneVerificationFilter,
        # User Segmentation
        AgeRangeFilter,
        LastLoginFilter,
        DaysSinceSignupFilter,
        ProfileCompletenessFilter,
        EventParticipationFilter,
        # NEW: Engagement Filters
        ConnectionActivityFilter,  # Priority 4: Engagement tracking
        ProfileSubmissionDetailFilter,  # Priority 3: 57% never submitted
        # Direct Fields
        "gender",
        "completion_status",
        CoachAssignmentFilter,
        "preferred_language",
        "created_at",
    )
    search_fields = ("user__username", "user__email", "location", "bio", "phone_number")
    ordering = ["-created_at"]  # Most recent profiles first
    filter_horizontal = ("interests_new", "qualities", "defects", "sought_qualities")
    readonly_fields = (
        "get_quick_status_summary",
        "get_photo_review_summary",
        "get_user_account_info",
        "user",
        "created_at",
        "updated_at",
        "approved_at",
        "get_assigned_coach",
        "phone_verified_at",
        "phone_verification_uid",
        "get_event_registrations",
        "get_connections_summary",
        "get_referral_code",
        "get_referral_count",
        "get_journey_progress",
        "outlook_contact_id",
        "apple_pass_serial",
        "google_wallet_object_id",
        # Onboarding-journey timestamps — set by the views, not by humans.
        "welcome_seen_at",
        "coach_intro_seen_at",
        # Wizard draft state — set by the profileWizard Alpine component.
        "get_draft_data_pretty",
        "last_draft_saved",
        "draft_expires_at",
    )
    actions = [
        issue_goodwill_credit,
        "promote_to_coach",
        "approve_profiles",
        "deactivate_profiles",
        "ban_users",
        "unban_users",
        "reset_phone_verification",
        "reset_onboarding_journey",
        "sync_to_outlook",
        "export_profiles_csv",
        "send_bulk_email",
        "merge_accounts",
        "lift_photo_review_moderation",
    ]
    inlines = [ProfileSubmissionProfileInline]
    change_list_template = "admin/crush_lu/crushprofile/change_list.html"
    fieldsets = (
        (
            "Quick Status",
            {
                "fields": ("get_quick_status_summary",),
                "description": _("At-a-glance status overview"),
            },
        ),
        (
            "User Account Information",
            {
                "fields": ("get_user_account_info",),
                "description": _(
                    "Django User account details with link to full user record"
                ),
            },
        ),
        (
            "Profile Basics",
            {
                "fields": (
                    "date_of_birth",
                    "gender",
                    "phone_number",
                    "not_on_whatsapp",
                    "location",
                    "preferred_language",
                    # Shown beside the language because it changes what the
                    # language MEANS: an unticked "en" is the default nobody
                    # touched, and off-prefix pages follow the browser instead.
                    # Tick it when a member asks for English in writing —
                    # otherwise only the switcher sets it.
                    "language_explicitly_set",
                    "event_languages",
                ),
                "description": _("Core profile information"),
            },
        ),
        (
            "Phone Verification",
            {
                "fields": (
                    "phone_verified",
                    "phone_verified_at",
                    "phone_verification_uid",
                ),
                "description": _(
                    "Phone verification via Firebase/Google Identity Platform SMS OTP"
                ),
            },
        ),
        (
            "Event Identity (2026 redesign)",
            {
                "fields": ("interests_new", "ask_me_about", "event_vibe"),
                "description": _(
                    "Structured event-profile content that replaces the legacy "
                    "free-text bio/interests below."
                ),
            },
        ),
        (
            "Matching & Personality Traits",
            {
                "fields": (
                    "qualities",
                    "defects",
                    "sought_qualities",
                    "first_step_preference",
                    "astro_enabled",
                ),
                "description": _(
                    "Qualities, defects, partner seeking criteria, and zodiac compatibility"
                ),
            },
        ),
        (
            "Legacy bio & interests (deprecated)",
            {
                "fields": ("bio", "interests"),
                "classes": ("collapse",),
                "description": _(
                    "DEPRECATED (Event Identity redesign): retained during "
                    "transition, coach-visible only. Do not add new content here."
                ),
            },
        ),
        (
            "Ideal Crush Preferences",
            {
                "fields": (
                    "preferred_age_min",
                    "preferred_age_max",
                    "preferred_genders",
                ),
                "description": _(
                    "Optional preferences the user set on their profile (soft preferences, not hard filters)"
                ),
            },
        ),
        (
            "Photos",
            {
                "fields": (
                    "get_photo_review_summary",
                    "photo_1",
                    "photo_2",
                    "photo_3",
                ),
                "description": _(
                    "Each status applies to the exact image file shown in that slot."
                ),
            },
        ),
        (
            "Privacy Settings",
            {
                "fields": ("show_full_name", "show_exact_age"),
            },
        ),
        (
            "Coach Assignment",
            {
                "fields": ("get_assigned_coach",),
                "description": _(
                    "View which coach is assigned to review this profile."
                ),
            },
        ),
        (
            "Profile Completion",
            {
                "fields": (
                    "completion_status",
                    "welcome_seen_at",
                    "intent_probe",
                    "coach_intro_seen_at",
                ),
                "classes": ("collapse",),
                "description": _(
                    "Track where the user is in the 7-step onboarding journey. "
                    "welcome_seen_at / coach_intro_seen_at are set by the views "
                    "when the user advances past those steps; intent_probe stores "
                    "the answer they chose on /welcome/."
                ),
            },
        ),
        (
            "Draft Data",
            {
                "fields": (
                    "get_draft_data_pretty",
                    "last_draft_saved",
                    "draft_expires_at",
                ),
                "classes": ("collapse",),
                "description": _(
                    "Auto-saved form state from the profile-build wizard. Cleared "
                    "on successful submission. Useful for debugging stuck users."
                ),
            },
        ),
        (
            "Wallet & Integrations",
            {
                "fields": (
                    "show_photo_on_wallet",
                    "apple_pass_serial",
                    "google_wallet_object_id",
                ),
                "classes": ("collapse",),
                "description": _("Digital wallet pass details"),
            },
        ),
        (
            "Status",
            {
                "fields": (
                    "verification_status",
                    "verification_method",
                    "is_approved",
                    "is_active",
                    "approved_at",
                    "assigned_coach",
                    "assigned_coach_at",
                ),
                "description": _(
                    "verification_method records HOW the profile was verified "
                    "(LuxID / coach at event / premium coach / legacy)."
                ),
            },
        ),
        (
            "Community Supporter",
            {
                "fields": ("is_community_supporter",),
                "description": _(
                    "Set when a donation is paid. Removed when a Mollie donation "
                    "is fully refunded or charged back and no other donation is "
                    "still paid. Tick it to restore the badge, for example after "
                    "a refund failed or a chargeback was reversed."
                ),
            },
        ),
        (
            "Metadata",
            {
                "fields": ("created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
        (
            "Event Registrations",
            {
                "fields": ("get_event_registrations",),
                "description": _("User event history and registrations"),
            },
        ),
        (
            "Connections",
            {
                "fields": ("get_connections_summary",),
                "description": _("Connections sent and received from events"),
            },
        ),
        (
            "Referrals",
            {
                "fields": ("get_referral_code", "get_referral_count"),
                "description": _("Referral code and conversions for this profile"),
            },
        ),
        (
            "Journey Progress",
            {
                "fields": ("get_journey_progress",),
                "description": _("Interactive journey experiences (Wonderland, etc.)"),
            },
        ),
        (
            "Outlook Contact Sync",
            {
                "fields": ("outlook_contact_id",),
                "classes": ("collapse",),
                "description": _("Microsoft Graph contact sync for caller ID"),
            },
        ),
    )

    def changelist_view(self, request, extra_context=None):
        """Add filter counts for quick filter tabs with mutually exclusive categories"""
        from allauth.account.models import EmailAddress
        from django.db.models import Exists, OuterRef

        extra_context = extra_context or {}

        # Mutually exclusive categories for clearer understanding
        total = CrushProfile.objects.count()
        approved = CrushProfile.objects.filter(verification_status="verified").count()

        # Incomplete: profile form not fully filled or not yet submitted
        incomplete_qs = CrushProfile.objects.filter(verification_status="incomplete")
        incomplete = incomplete_qs.count()

        # Incomplete with phone verified (users who verified phone but didn't finish profile)
        incomplete_verified = incomplete_qs.filter(phone_verified=True).count()

        # Incomplete without phone verified
        incomplete_unverified = incomplete_qs.filter(phone_verified=False).count()

        # Awaiting Verification: Profile submitted, waiting for LuxId
        awaiting_review = CrushProfile.objects.filter(
            verification_status="pending"
        ).count()

        # NEW: Email verification count (Priority 1)
        unverified_email = CrushProfile.objects.filter(
            ~Exists(
                EmailAddress.objects.filter(user_id=OuterRef("user_id"), verified=True)
            )
        ).count()

        # NEW: Privacy-conscious users (Priority 2)
        high_privacy = CrushProfile.objects.filter(
            show_full_name=False,
            show_exact_age=False,
        ).count()

        name_privacy = CrushProfile.objects.filter(show_full_name=False).count()

        # Never finished the profile (Priority 3): the "Submission History"
        # filter's own definition, which this count's quick filter opens.
        never_submitted = never_submitted_profiles(CrushProfile.objects.all()).count()

        # NEW: No connections (Priority 4)
        from crush_lu.models import EventConnection

        no_connections = CrushProfile.objects.filter(
            ~Exists(
                EventConnection.objects.filter(
                    Q(requester__crushprofile__id=OuterRef("id"))
                    | Q(recipient__crushprofile__id=OuterRef("id"))
                )
            )
        ).count()

        # NEW: Users without profiles (signed in but never started profile creation)
        from django.contrib.auth.models import User

        users_without_profile = User.objects.filter(
            ~Exists(CrushProfile.objects.filter(user_id=OuterRef("id")))
        ).count()

        extra_context["filter_counts"] = {
            "total": total,
            "approved": approved,
            "awaiting_review": awaiting_review,
            "incomplete": incomplete,
            "incomplete_verified": incomplete_verified,
            "incomplete_unverified": incomplete_unverified,
            # New production-informed counts
            "unverified_email": unverified_email,
            "high_privacy": high_privacy,
            "name_privacy": name_privacy,
            "never_submitted": never_submitted,
            "no_connections": no_connections,
            "users_without_profile": users_without_profile,
        }

        return super().changelist_view(request, extra_context=extra_context)

    def get_user_link(self, obj):
        """Display user's full name (or username) with approval status"""
        status = "✅" if obj.is_approved else "⏳"
        full_name = obj.user.get_full_name()
        if full_name:
            return format_html(
                '<strong>{}</strong> <span style="color: #888; font-size: 11px;">({})</span> {}',
                full_name,
                obj.user.username,
                status,
            )
        return format_html("<strong>{}</strong> {}", obj.user.username, status)

    get_user_link.short_description = _("User")
    get_user_link.admin_order_field = "user__username"

    def get_email(self, obj):
        """Display user's email address"""
        return obj.user.email

    get_email.short_description = _("Email")
    get_email.admin_order_field = "user__email"

    def get_photo_preview(self, obj):
        """Display profile photo thumbnail (first available photo)"""
        photo = obj.photo_1 or obj.photo_2 or obj.photo_3
        if photo:
            return format_html(
                '<img src="{}" style="width: 50px; height: 50px; border-radius: 50%; object-fit: cover;" />',
                photo.url,
            )
        return mark_safe('<span style="color: #999;">No photo</span>')

    get_photo_preview.short_description = _("Photo")

    def get_photo_review_summary(self, obj):
        states = {
            state.photo_field: state
            for state in obj.photo_review_states.select_related("reviewed_by__user")
        }
        profile_status_labels = dict(CrushProfile.PHOTO_REVIEW_STATUS_CHOICES)
        state_status_labels = dict(ProfilePhotoReviewState.STATUS_CHOICES)
        rows = []
        for photo_field, label in (
            ("photo_1", _("Primary photo")),
            ("photo_2", _("Photo 2")),
            ("photo_3", _("Photo 3")),
        ):
            key = getattr(getattr(obj, photo_field), "name", "") or ""
            state = states.get(photo_field)
            if state is not None and state.photo_key == key:
                status = state.status
                reviewer = state.reviewed_by
                reviewed_at = state.reviewed_at
                status_label = state_status_labels.get(status, status)
            elif photo_field == "photo_1":
                status = obj.get_photo_field_review_status(photo_field)
                reviewer = obj.photo_reviewed_by
                reviewed_at = obj.photo_reviewed_at
                status_label = profile_status_labels.get(status, status)
            else:
                status_label = _("Pending Review") if key else _("No image")
                reviewer = None
                reviewed_at = None

            reviewer_name = (
                reviewer.user.get_full_name() or reviewer.user.username
                if reviewer
                else _("Not reviewed")
            )
            timestamp = (
                timezone.localtime(reviewed_at).strftime("%Y-%m-%d %H:%M")
                if reviewed_at
                else ""
            )
            rows.append((label, status_label, reviewer_name, timestamp))
        return format_html_join(
            "",
            "<div><strong>{}:</strong> {} — {} {}</div>",
            rows,
        )

    get_photo_review_summary.short_description = _("Coach photo review")

    def phone_verified_icon(self, obj):
        """Display phone verification status with icon"""
        if obj.phone_verified:
            return mark_safe(
                '<span style="color: green;" title="Phone verified">✅</span>'
            )
        else:
            return mark_safe(
                '<span style="color: red;" title="Phone not verified">❌</span>'
            )

    phone_verified_icon.short_description = _("Phone")
    phone_verified_icon.admin_order_field = "phone_verified"

    def get_language_display(self, obj):
        """Display user's preferred language with flag"""
        flags = {"en": "🇬🇧", "de": "🇩🇪", "fr": "🇫🇷"}
        flag = flags.get(obj.preferred_language, "")
        lang_name = (
            obj.get_preferred_language_display()
            if hasattr(obj, "get_preferred_language_display")
            else obj.preferred_language
        )
        return format_html("{} {}", flag, lang_name)

    get_language_display.short_description = _("Lang")
    get_language_display.admin_order_field = "preferred_language"

    def is_coach(self, obj):
        """Check if this user is also a coach"""
        return hasattr(obj.user, "crushcoach")

    is_coach.boolean = True
    is_coach.short_description = _("Is Coach")

    def get_consent_status(self, obj):
        """Display consent status icons for Crush.lu"""
        if not hasattr(obj.user, "data_consent"):
            return mark_safe('<span style="color: red;">❌ No consent</span>')

        consent = obj.user.data_consent
        crushlu_icon = "✅" if consent.crushlu_consent_given else "❌"
        # The flag alone does not say "banned": a member who deleted their
        # own profile carries it too.
        state, _text = return_blocks.admin_summary(consent)
        ban_icon = {"banned": " 🚫", "left": " 🚪"}.get(state, "")
        ban_label = {"banned": " (BANNED)", "left": " (left)"}.get(state, "")

        return format_html(
            '<span title="Crush.lu: {}{}">Crush:{}{}</span>',
            "Given" if consent.crushlu_consent_given else "Not given",
            ban_label,
            crushlu_icon,
            ban_icon,
        )

    get_consent_status.short_description = _("📋 Consent")

    def outlook_synced(self, obj):
        """Display Outlook contact sync status with icon"""
        if obj.outlook_contact_id:
            return mark_safe(
                '<span style="color: green;" title="Synced to Outlook">📇</span>'
            )
        elif obj.phone_number:
            return mark_safe(
                '<span style="color: orange;" title="Not synced (has phone)">⏳</span>'
            )
        else:
            return mark_safe(
                '<span style="color: gray;" title="No phone number">—</span>'
            )

    outlook_synced.short_description = _("Outlook")
    outlook_synced.admin_order_field = "outlook_contact_id"

    def get_assigned_coach(self, obj):
        """Display the permanently assigned coach (direct FK on profile)."""
        coach = obj.assigned_coach
        if coach:
            coach_url = reverse(
                "crush_admin:crush_lu_crushcoach_change", args=[coach.pk]
            )
            return format_html(
                '<a href="{}" style="color: #9B59B6; font-weight: bold;">{}</a>',
                coach_url,
                coach.user.get_full_name() or coach.user.username,
            )
        return mark_safe('<em style="color: #dc3545;">No coach assigned</em>')

    get_assigned_coach.short_description = _("Assigned Coach")

    def get_event_registrations(self, obj):
        """Display event registrations for this user as HTML table"""
        registrations = (
            EventRegistration.objects.filter(user=obj.user)
            .select_related("event")
            .order_by("-registered_at")[:10]
        )
        if not registrations:
            return mark_safe('<em style="color: #999;">No event registrations yet</em>')

        html = (
            '<table style="width: 100%; border-collapse: collapse; font-size: 13px;">'
        )
        html += '<tr style="background: #f5f5f5;"><th style="padding: 8px; text-align: left; border: 1px solid #ddd;">Event</th>'
        html += '<th style="padding: 8px; text-align: left; border: 1px solid #ddd;">Status</th>'
        html += '<th style="padding: 8px; text-align: left; border: 1px solid #ddd;">Date</th>'
        html += '<th style="padding: 8px; text-align: left; border: 1px solid #ddd;">Actions</th></tr>'

        for reg in registrations:
            status_colors = {
                "confirmed": "#28a745",
                "pending": "#ffc107",
                "waitlist": "#17a2b8",
                "waitlist_closed": "#6c757d",
                "cancelled": "#dc3545",
                "attended": "#28a745",
                "no_show": "#dc3545",
            }
            status_color = status_colors.get(reg.status, "#666")
            reg_url = reverse(
                "crush_admin:crush_lu_eventregistration_change", args=[reg.pk]
            )
            event_url = reverse(
                "crush_admin:crush_lu_meetupevent_change", args=[reg.event.pk]
            )

            html += "<tr>"
            html += f'<td style="padding: 8px; border: 1px solid #ddd;"><a href="{event_url}">{reg.event.title}</a></td>'
            html += f'<td style="padding: 8px; border: 1px solid #ddd;"><span style="color: {status_color}; font-weight: bold;">{reg.get_status_display()}</span></td>'
            html += f'<td style="padding: 8px; border: 1px solid #ddd;">{reg.registered_at.strftime("%Y-%m-%d")}</td>'
            html += f'<td style="padding: 8px; border: 1px solid #ddd;"><a href="{reg_url}">View</a></td>'
            html += "</tr>"

        html += "</table>"

        total = EventRegistration.objects.filter(user=obj.user).count()
        if total > 10:
            html += f'<p style="color: #666; font-size: 12px; margin-top: 8px;">Showing 10 of {total} registrations</p>'

        return mark_safe(html)

    get_event_registrations.short_description = _("Event Registrations")

    def get_connections_summary(self, obj):
        """Display connections sent/received as HTML table"""
        sent = (
            EventConnection.objects.filter(requester=obj.user)
            .select_related("recipient", "event")
            .order_by("-requested_at")[:5]
        )
        received = (
            EventConnection.objects.filter(recipient=obj.user)
            .select_related("requester", "event")
            .order_by("-requested_at")[:5]
        )

        if not sent.exists() and not received.exists():
            return mark_safe('<em style="color: #999;">No connections yet</em>')

        html = ""

        if sent:
            html += '<strong style="color: #9B59B6;">Connections Sent:</strong>'
            html += '<table style="width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 15px;">'
            html += '<tr style="background: #f5f5f5;"><th style="padding: 6px; text-align: left; border: 1px solid #ddd;">To</th>'
            html += '<th style="padding: 6px; text-align: left; border: 1px solid #ddd;">Event</th>'
            html += '<th style="padding: 6px; text-align: left; border: 1px solid #ddd;">Status</th></tr>'

            for conn in sent:
                status_colors = {
                    "pending": "#ffc107",
                    "accepted": "#28a745",
                    "declined": "#dc3545",
                    "shared": "#9B59B6",
                }
                status_color = status_colors.get(conn.status, "#666")
                conn_url = reverse(
                    "crush_admin:crush_lu_eventconnection_change", args=[conn.pk]
                )

                html += "<tr>"
                html += f'<td style="padding: 6px; border: 1px solid #ddd;">{conn.recipient.get_full_name() or conn.recipient.username}</td>'
                html += f'<td style="padding: 6px; border: 1px solid #ddd;">{conn.event.title}</td>'
                html += f'<td style="padding: 6px; border: 1px solid #ddd;"><a href="{conn_url}" style="color: {status_color};">{conn.get_status_display()}</a></td>'
                html += "</tr>"
            html += "</table>"

        if received:
            html += '<strong style="color: #FF6B9D;">Connections Received:</strong>'
            html += '<table style="width: 100%; border-collapse: collapse; font-size: 13px;">'
            html += '<tr style="background: #f5f5f5;"><th style="padding: 6px; text-align: left; border: 1px solid #ddd;">From</th>'
            html += '<th style="padding: 6px; text-align: left; border: 1px solid #ddd;">Event</th>'
            html += '<th style="padding: 6px; text-align: left; border: 1px solid #ddd;">Status</th></tr>'

            for conn in received:
                status_colors = {
                    "pending": "#ffc107",
                    "accepted": "#28a745",
                    "declined": "#dc3545",
                    "shared": "#9B59B6",
                }
                status_color = status_colors.get(conn.status, "#666")
                conn_url = reverse(
                    "crush_admin:crush_lu_eventconnection_change", args=[conn.pk]
                )

                html += "<tr>"
                html += f'<td style="padding: 6px; border: 1px solid #ddd;">{conn.requester.get_full_name() or conn.requester.username}</td>'
                html += f'<td style="padding: 6px; border: 1px solid #ddd;">{conn.event.title}</td>'
                html += f'<td style="padding: 6px; border: 1px solid #ddd;"><a href="{conn_url}" style="color: {status_color};">{conn.get_status_display()}</a></td>'
                html += "</tr>"
            html += "</table>"

        return mark_safe(html)

    get_connections_summary.short_description = _("Connections")

    def get_referral_code(self, obj):
        code = (
            ReferralCode.objects.filter(referrer=obj, is_active=True)
            .order_by("-created_at")
            .first()
        )
        return code.code if code else "—"

    get_referral_code.short_description = _("Referral Code")

    def get_referral_count(self, obj):
        converted = ReferralAttribution.objects.filter(
            referrer=obj, status=ReferralAttribution.Status.CONVERTED
        ).count()
        pending = ReferralAttribution.objects.filter(
            referrer=obj, status=ReferralAttribution.Status.PENDING
        ).count()
        return f"{converted} converted / {pending} pending"

    get_referral_count.short_description = _("Referrals")

    def get_draft_data_pretty(self, obj):
        """Render the JSON draft_data as a readable code block."""
        import json as _json

        if not obj.draft_data:
            return mark_safe('<em style="color:#888">No draft saved.</em>')
        try:
            pretty = _json.dumps(
                obj.draft_data, indent=2, ensure_ascii=False, default=str
            )
        except (TypeError, ValueError):
            pretty = str(obj.draft_data)
        return format_html(
            '<pre style="background:#1e1e1e;color:#eee;padding:10px;'
            "border-radius:6px;max-height:400px;overflow:auto;"
            'font-size:12px;line-height:1.4;white-space:pre-wrap;">{}</pre>',
            pretty,
        )

    get_draft_data_pretty.short_description = _("Draft data (JSON)")

    def get_user_account_info(self, obj):
        """Display comprehensive User account information as HTML block"""
        user = obj.user
        user_url = reverse("admin:auth_user_change", args=[user.pk])

        date_joined = (
            user.date_joined.strftime("%Y-%m-%d %H:%M") if user.date_joined else "N/A"
        )
        last_login = (
            user.last_login.strftime("%Y-%m-%d %H:%M") if user.last_login else "Never"
        )
        user_status = "🟢 Active" if user.is_active else "🔴 Inactive"

        # Get consent information
        consent_html = ""
        if hasattr(user, "data_consent"):
            consent = user.data_consent

            # PowerUp consent
            if consent.powerup_consent_given:
                powerup_date = (
                    consent.powerup_consent_date.strftime("%Y-%m-%d %H:%M")
                    if consent.powerup_consent_date
                    else "Unknown"
                )
                powerup_ip = (
                    f" from {consent.powerup_consent_ip}"
                    if consent.powerup_consent_ip
                    else ""
                )
                powerup_status = f'<span style="color: green;">✅ Given on {powerup_date}{powerup_ip}</span>'
            else:
                powerup_status = '<span style="color: red;">❌ Not given</span>'

            # Crush.lu consent
            if consent.crushlu_consent_given:
                crushlu_date = (
                    consent.crushlu_consent_date.strftime("%Y-%m-%d %H:%M")
                    if consent.crushlu_consent_date
                    else "Unknown"
                )
                crushlu_ip = (
                    f" from {consent.crushlu_consent_ip}"
                    if consent.crushlu_consent_ip
                    else ""
                )
                crushlu_status = f'<span style="color: green;">✅ Given on {crushlu_date}{crushlu_ip}</span>'
            else:
                crushlu_status = '<span style="color: red;">❌ Not given</span>'

            # A ban by the team, or a member who deleted their own profile.
            ban_status = ban_status_html(consent)

            consent_html = f"""
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>PowerUp Consent:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{powerup_status}</td>
                </tr>
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>Crush.lu Consent:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{crushlu_status}</td>
                </tr>
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>Ban Status:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{ban_status}</td>
                </tr>
            """
        else:
            consent_html = """
                <tr>
                    <td colspan="2" style="padding: 6px 12px; border-bottom: 1px solid #eee; background: #fff3cd;">
                        <span style="color: #856404;">⚠️ No consent record found for this user</span>
                    </td>
                </tr>
            """

        html = f"""
        <div style="background: #f8f9fa; border: 1px solid #e9ecef; border-radius: 8px; padding: 15px; margin-bottom: 10px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px;">
                <h4 style="margin: 0; color: #9B59B6;">👤 Django User Account</h4>
                <a href="{user_url}" style="background: linear-gradient(90deg, #9B59B6, #FF6B9D); color: white; padding: 8px 16px; text-decoration: none; border-radius: 4px; font-size: 12px; font-weight: bold;">
                    View Full User Record →
                </a>
            </div>
            <table style="width: 100%; border-collapse: collapse;">
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee; width: 30%;"><strong>Username:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{user.username}</td>
                </tr>
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>Email:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{user.email}</td>
                </tr>
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>Full Name:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{user.first_name} {user.last_name}</td>
                </tr>
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>Account Status:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{user_status}</td>
                </tr>
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>Date Joined:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{date_joined}</td>
                </tr>
                <tr>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;"><strong>Last Login:</strong></td>
                    <td style="padding: 6px 12px; border-bottom: 1px solid #eee;">{last_login}</td>
                </tr>
                {consent_html}
            </table>
        </div>
        """
        return mark_safe(html)

    get_user_account_info.short_description = _("User Account Details")

    def get_journey_progress(self, obj):
        """Display journey progress for this user as HTML"""
        user = obj.user

        # linked_user only: a name match showed a namesake's journey here
        special_exp = SpecialUserExperience.active_for_user(user)

        if not special_exp:
            return mark_safe(
                '<em style="color: #999;">No special experience configured for this user</em>'
            )

        journeys = JourneyConfiguration.objects.filter(
            special_experience=special_exp
        ).prefetch_related("chapters")

        if not journeys.exists():
            exp_url = reverse(
                "crush_admin:crush_lu_specialuserexperience_change",
                args=[special_exp.pk],
            )
            return format_html(
                '<div style="background: #fff3cd; padding: 10px; border-radius: 4px;">'
                "⚠️ Special Experience exists but no journeys configured. "
                '<a href="{}">Configure Journey →</a></div>',
                exp_url,
            )

        html = '<div style="background: #f8f9fa; border: 1px solid #e9ecef; border-radius: 8px; padding: 15px;">'
        html += (
            '<h4 style="margin: 0 0 15px 0; color: #9B59B6;">🗺️ Journey Progress</h4>'
        )

        for journey in journeys:
            journey_url = reverse(
                "crush_admin:crush_lu_journeyconfiguration_change", args=[journey.pk]
            )

            progress = JourneyProgress.objects.filter(
                user=user, journey=journey
            ).first()

            html += '<div style="border: 1px solid #ddd; border-radius: 6px; padding: 12px; margin-bottom: 10px; background: white;">'
            html += '<div style="display: flex; justify-content: space-between; align-items: center;">'
            html += f'<strong><a href="{journey_url}" style="color: #9B59B6;">{journey.journey_name}</a></strong>'

            if progress:
                if progress.is_completed:
                    status_badge = '<span style="background: #28a745; color: white; padding: 2px 8px; border-radius: 12px; font-size: 11px;">✅ Completed</span>'
                else:
                    status_badge = f'<span style="background: #17a2b8; color: white; padding: 2px 8px; border-radius: 12px; font-size: 11px;">🔄 Chapter {progress.current_chapter}/{journey.total_chapters}</span>'
                html += f"{status_badge}"
            else:
                html += '<span style="background: #6c757d; color: white; padding: 2px 8px; border-radius: 12px; font-size: 11px;">Not Started</span>'

            html += "</div>"

            if progress:
                progress_url = reverse(
                    "crush_admin:crush_lu_journeyprogress_change", args=[progress.pk]
                )
                completion_pct = progress.completion_percentage

                html += f"""
                <div style="margin-top: 10px;">
                    <div style="background: #e9ecef; border-radius: 4px; height: 8px; overflow: hidden;">
                        <div style="background: linear-gradient(90deg, #9B59B6, #FF6B9D); width: {completion_pct}%; height: 100%;"></div>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-top: 6px; font-size: 12px; color: #666;">
                        <span>📊 {completion_pct}% Complete</span>
                        <span>🏆 {progress.total_points} points</span>
                        <span>⏱️ {progress.total_time_seconds // 60} min</span>
                        <a href="{progress_url}" style="color: #9B59B6;">View Details →</a>
                    </div>
                </div>
                """

                if progress.final_response:
                    response_display = (
                        "💫 Yes!"
                        if progress.final_response == "yes"
                        else "✨ Thinking..."
                    )
                    html += f'<div style="margin-top: 8px; padding: 6px 10px; background: #f0e6f7; border-radius: 4px; font-size: 12px;"><strong>Final Response:</strong> {response_display}</div>'

            html += "</div>"

        html += "</div>"
        return mark_safe(html)

    get_journey_progress.short_description = _("Journey Progress")

    def get_quick_status_summary(self, obj):
        """Display a quick visual status summary at the top"""
        verification_map = {
            "verified": ("#28a745", "✅ Verified"),
            "pending": ("#ffc107", "📝 Pending Verification"),
            "incomplete": ("#dc3545", "🔄 Incomplete"),
            "rejected": ("#dc3545", "❌ Rejected"),
        }
        profile_color, profile_status = verification_map.get(
            obj.verification_status, ("#666", obj.verification_status or "Unknown")
        )

        comp_icon, comp_text = ("", "")  # legacy wizard step display removed

        phone_status = "✅ Verified" if obj.phone_verified else "❌ Not Verified"
        phone_color = "#28a745" if obj.phone_verified else "#dc3545"

        active_status = "🟢 Active" if obj.is_active else "🔴 Inactive"

        html = f"""
        <div style="display: flex; gap: 20px; flex-wrap: wrap; margin-bottom: 15px;">
            <div style="background: {profile_color}22; border: 1px solid {profile_color}; border-radius: 6px; padding: 8px 15px;">
                <span style="color: {profile_color}; font-weight: bold;">{profile_status}</span>
            </div>
            <div style="background: #f8f9fa; border: 1px solid #ddd; border-radius: 6px; padding: 8px 15px;">
                <span>{comp_icon} Profile: {comp_text}</span>
            </div>
            <div style="background: {phone_color}22; border: 1px solid {phone_color}; border-radius: 6px; padding: 8px 15px;">
                <span style="color: {phone_color};">📱 {phone_status}</span>
            </div>
            <div style="background: #f8f9fa; border: 1px solid #ddd; border-radius: 6px; padding: 8px 15px;">
                <span>{active_status}</span>
            </div>
        </div>
        """
        return mark_safe(html)

    get_quick_status_summary.short_description = _("Status Summary")

    @admin.action(description=_("Promote selected profiles to Crush Coach role"))
    def promote_to_coach(self, request, queryset):
        """Convert dating profiles to coaches"""
        promoted_count = 0
        errors = []

        for profile in queryset:
            if hasattr(profile.user, "crushcoach"):
                errors.append(f"{profile.user.username} is already a coach")
                continue

            try:
                with transaction.atomic():
                    CrushCoach.objects.create(
                        user=profile.user,
                        bio=profile.bio,
                        is_active=True,
                        max_active_reviews=10,
                    )

                    profile.is_active = False
                    profile.save()

                    promoted_count += 1

            except Exception as e:
                errors.append(f"{profile.user.username}: {str(e)}")

        if promoted_count > 0:
            django_messages.success(
                request,
                f"Successfully promoted {promoted_count} profile(s) to Crush Coach. "
                f"Their dating profiles have been deactivated.",
            )

        for error in errors:
            django_messages.error(request, error)

    @admin.action(
        description=_("Approve selected profiles (requires completed screening call)")
    )
    def approve_profiles(self, request, queryset):
        now = timezone.now()
        approved_count = 0
        skipped_count = 0
        already_verified = 0
        skipped_underage = 0
        for profile in queryset:
            # Check if there's a submission with completed screening call
            submission = (
                ProfileSubmission.objects.filter(
                    profile=profile, review_call_completed=True
                )
                .order_by("-submitted_at")
                .first()
            )
            if not submission:
                skipped_count += 1
                continue
            if profile.verification_status != "verified" and is_underage(profile):
                skipped_underage += 1
                continue
            if _admin_approve_profile(profile, now):
                approved_count += 1
            else:
                already_verified += 1
        if approved_count > 0:
            django_messages.success(
                request, _("Approved %(count)s profile(s)") % {"count": approved_count}
            )
        _warn_about_skipped_minors(request, skipped_underage)
        if already_verified > 0:
            django_messages.info(
                request,
                _("%(count)s profile(s) were already verified and left unchanged")
                % {"count": already_verified},
            )
        if skipped_count > 0:
            django_messages.warning(
                request,
                _("Skipped %(count)s profile(s) - no completed screening call found")
                % {"count": skipped_count},
            )

    @admin.action(description=_("Deactivate selected profiles"))
    def deactivate_profiles(self, request, queryset):
        updated = queryset.update(is_active=False)
        django_messages.success(
            request, _("Deactivated %(count)s profile(s)") % {"count": updated}
        )

    @admin.action(description=_("🚫 Ban selected users from Crush.lu"))
    def ban_users(self, request, queryset):
        """Ban selected users from Crush.lu via their profiles."""
        count = sum(
            1
            for profile in queryset.select_related("user")
            if return_blocks.ban(profile.user)
        )
        if count > 0:
            django_messages.success(
                request, _("Banned %(count)s user(s) from Crush.lu.") % {"count": count}
            )
        else:
            django_messages.warning(request, _("No users to ban (already banned)."))

    @admin.action(description=_("✅ Unban selected users"))
    def unban_users(self, request, queryset):
        """Unban selected users via their profiles (see ``users.unban_users``)."""
        report_unban(
            self,
            request,
            Counter(
                return_blocks.unban(profile.user)
                for profile in queryset.select_related("user")
            ),
        )

    @admin.action(description=_("Reset phone verification (allows re-verification)"))
    def reset_phone_verification(self, request, queryset):
        """Reset phone verification for selected profiles."""
        reset_count = 0
        for profile in queryset:
            if profile.phone_verified:
                profile.reset_phone_verification()
                reset_count += 1

        if reset_count > 0:
            django_messages.success(
                request,
                f"Reset phone verification for {reset_count} profile(s). "
                f"Users can now verify a new phone number.",
            )
        else:
            django_messages.warning(
                request, "No profiles had phone verification to reset."
            )

    @admin.action(description=_("Reset onboarding journey (send back to /welcome/)"))
    def reset_onboarding_journey(self, request, queryset):
        """Clear the journey timestamps so selected users land on step 1 /welcome/ again.

        Does NOT touch phone_verified or profile content — this only rewinds
        the journey progression (welcome_seen_at, intent_probe, coach_intro_seen_at).
        Use in combination with reset_phone_verification if you need a full rewind
        to step 2.
        """
        count = queryset.update(
            welcome_seen_at=None,
            intent_probe="",
            coach_intro_seen_at=None,
        )
        if count:
            django_messages.success(
                request,
                _(
                    "Reset onboarding journey for %(count)s profile(s). "
                    "They'll land on /welcome/ on their next visit."
                )
                % {"count": count},
            )
        else:
            django_messages.warning(request, _("No profiles selected."))

    @admin.action(
        description=_("Lift photo review flag (send photo back to coach review)")
    )
    def lift_photo_review_moderation(self, request, queryset):
        """Return a coach-moderated photo to the coach review queue.

        The only path that lifts a fake flag (a new upload never does) or a
        revision request once the reviewing coach's 15-minute Undo is gone.
        The current photo is reviewed again; a coach exclusion is a separate
        lever with its own audit (Crush Connect membership admin) and stays.
        Audited in the admin history of each profile.
        """
        from crush_lu.models import CrushConnectMembership

        moderated = ("flagged_fake", "needs_revision")
        lifted = still_excluded = 0
        candidates = queryset.filter(
            Q(photo_review_status__in=moderated)
            | Q(photo_review_states__status="needs_revision")
        ).distinct()
        for pk in candidates.values_list("pk", flat=True):
            with transaction.atomic():
                profile = (
                    CrushProfile.objects.select_for_update(of=("self",))
                    .select_related("user")
                    .filter(pk=pk)
                    .first()
                )
                if profile is None:
                    continue
                old_status = profile.photo_review_status
                if old_status in moderated:
                    if not CrushProfile.objects.filter(
                        pk=pk, photo_review_status=old_status
                    ).update(
                        photo_review_status="pending",
                        photo_review_key="",
                        photo_reviewed_at=None,
                        photo_reviewed_by=None,
                        photo_review_notes="",
                    ):
                        continue
                if old_status == "flagged_fake":
                    # A suspected fake goes back to coach review, not straight
                    # back in front of members: every photo is reviewed again
                    # and nothing stays published until a coach approves it
                    # (services/photo_publication). A held approved file that
                    # is no longer live has no other reference: delete it.
                    from crush_lu.services.photo_publication import (
                        delete_held_photos_on_commit,
                    )

                    delete_held_photos_on_commit(profile)
                    ProfilePhotoReviewState.objects.filter(profile_id=pk).delete()
                    PublishedProfilePhoto.objects.filter(profile_id=pk).delete()
                else:
                    # Every slot's revision request, current file or not.
                    if (
                        not ProfilePhotoReviewState.objects.filter(
                            profile_id=pk, status="needs_revision"
                        ).delete()[0]
                        and old_status not in moderated
                    ):
                        continue
                self.log_change(
                    request,
                    profile,
                    f"Lifted photo review status '{old_status}' -> 'pending'",
                )
            lifted += 1
            still_excluded += CrushConnectMembership.objects.filter(
                user_id=profile.user_id, excluded_by_coach=True
            ).exists()

        if not lifted:
            django_messages.warning(
                request, _("No selected profile has a flagged or revision photo.")
            )
            return
        django_messages.success(
            request,
            _(
                "Lifted the photo review decision for %(count)s profile(s). "
                "Their current photo is back in the coach review queue."
            )
            % {"count": lifted},
        )
        if still_excluded:
            django_messages.warning(
                request,
                _(
                    "%(count)s of them are still excluded from Crush Connect. "
                    "Review that exclusion in the Crush Connect membership admin."
                )
                % {"count": still_excluded},
            )

    @admin.action(description=_("Sync selected profiles to Outlook contacts"))
    def sync_to_outlook(self, request, queryset):
        """Sync selected profiles to Outlook contacts via Microsoft Graph API."""
        from crush_lu.services.graph_contacts import (
            GraphContactsService,
            is_sync_enabled,
        )

        if not is_sync_enabled():
            django_messages.warning(
                request,
                "Outlook contact sync is disabled for this environment. "
                "Set OUTLOOK_CONTACT_SYNC_ENABLED=true in production.",
            )
            return

        try:
            service = GraphContactsService()
        except Exception as e:
            django_messages.error(
                request,
                _("Failed to initialize sync service: %(error)s") % {"error": e},
            )
            return

        synced = 0
        skipped = 0
        errors = 0

        for profile in queryset.select_related("user"):
            if not profile.phone_number:
                skipped += 1
                continue

            try:
                result = service.sync_profile(profile)
                if result:
                    synced += 1
                else:
                    errors += 1
            except Exception:
                errors += 1

        if synced > 0:
            django_messages.success(
                request,
                _("Synced %(count)s profile(s) to Outlook contacts.")
                % {"count": synced},
            )
        if skipped > 0:
            django_messages.info(
                request,
                _("Skipped %(count)s profile(s) without phone numbers.")
                % {"count": skipped},
            )
        if errors > 0:
            django_messages.error(
                request, _("Failed to sync %(count)s profile(s).") % {"count": errors}
            )

    @admin.action(description=_("Export selected profiles to CSV"))
    def export_profiles_csv(self, request, queryset):
        """Export selected profiles to CSV"""
        import csv
        from django.http import HttpResponse
        from datetime import datetime

        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="crush_profiles_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv"'
        )

        writer = csv.writer(response)
        writer.writerow(
            [
                "Username",
                "Email",
                "First Name",
                "Last Name",
                "Age",
                "Gender",
                "Location",
                "Phone",
                "Is Approved",
                "Is Active",
                "Approved Date",
                "Created Date",
                "Completion Status",
            ]
        )

        for profile in queryset.select_related("user"):
            writer.writerow(
                [
                    profile.user.username,
                    profile.user.email,
                    profile.user.first_name,
                    profile.user.last_name,
                    profile.age,
                    profile.gender,
                    profile.location,
                    profile.phone_number,
                    "Yes" if profile.is_approved else "No",
                    "Yes" if profile.is_active else "No",
                    (
                        profile.approved_at.strftime("%Y-%m-%d %H:%M")
                        if profile.approved_at
                        else "Not yet"
                    ),
                    profile.created_at.strftime("%Y-%m-%d %H:%M"),
                    profile.verification_status,
                ]
            )

        django_messages.success(
            request,
            _("Exported %(count)s profile(s) to CSV.") % {"count": queryset.count()},
        )
        return response

    @admin.action(description=_("Send bulk email to selected users"))
    def send_bulk_email(self, request, queryset):
        """Redirect to bulk email composition form with selected user IDs"""
        from django.contrib import messages

        # Get all user emails from selected profiles
        emails = list(queryset.values_list("user__email", flat=True))

        if not emails:
            messages.warning(request, "No profiles selected for email.")
            return

        # Store selected profile IDs in session for the email form
        request.session["bulk_email_profile_ids"] = list(
            queryset.values_list("pk", flat=True)
        )
        request.session["bulk_email_count"] = len(emails)

        # For now, show a summary message with instructions
        # In the future, this can redirect to a custom email composition view
        email_list = ", ".join(emails[:10])
        if len(emails) > 10:
            email_list += f"... and {len(emails) - 10} more"

        messages.info(
            request,
            f"📧 Ready to email {len(emails)} user(s). "
            f"Recipients: {email_list}. "
            f"Use the Email Preferences panel or your email client to send messages.",
        )

        # Could redirect to a custom bulk email form:
        # return HttpResponseRedirect(f'/crush-admin/bulk-email/?profiles={",".join(map(str, queryset.values_list("pk", flat=True)))}')

    @admin.action(
        description=_("Merge two accounts (select exactly 2, superuser only)")
    )
    def merge_accounts(self, request, queryset):
        """Redirect to merge confirmation page with two selected profiles."""
        if not request.user.is_superuser:
            django_messages.error(request, _("Only superusers can merge accounts."))
            return

        if queryset.count() != 2:
            django_messages.error(
                request, _("Please select exactly 2 profiles to merge.")
            )
            return

        profiles = list(queryset.select_related("user"))
        # Store profile IDs in session for the confirmation page
        request.session["merge_profile_ids"] = [p.pk for p in profiles]

        from django.http import HttpResponseRedirect

        return HttpResponseRedirect("/crush-admin/merge-accounts/")

    def get_queryset(self, request):
        """
        Optimize queries with select_related and prefetch_related.
        Non-superuser coaches only see profiles assigned to them.
        """
        qs = super().get_queryset(request)
        qs = qs.select_related("user").prefetch_related(
            Prefetch(
                "profilesubmission_set",
                queryset=ProfileSubmission.objects.select_related("coach__user"),
                to_attr="_prefetched_submissions",
            )
        )
        if not request.user.is_superuser:
            # Coaches see only profiles with submissions assigned to them
            qs = qs.filter(profilesubmission__coach__user=request.user)
        return qs


class CallAttemptInline(admin.TabularInline):
    """Inline for viewing call attempts in profile submission"""

    from crush_lu.models import CallAttempt

    model = CallAttempt
    extra = 0
    readonly_fields = ["attempt_date", "coach"]
    fields = ["attempt_date", "result", "failure_reason", "notes", "coach"]
    can_delete = False  # Preserve audit trail

    def has_add_permission(self, request, obj=None):
        return False  # Only created through coach interface


class ProfileSubmissionAdmin(admin.ModelAdmin):
    form = ProfileSubmissionAdminForm
    list_display = (
        "get_profile_link",
        "get_user_email",
        "get_workflow_status",
        "coach",
        "get_pending_time",
        "status",
        "review_call_completed",
        "submitted_at",
    )
    list_filter = (
        "status",
        ReviewTimeFilter,
        SubmissionWorkflowFilter,
        DaysPendingApprovalFilter,
        "review_call_completed",
        "coach",
        "submitted_at",
    )
    search_fields = (
        "profile__user__username",
        "profile__user__email",
        "coach__user__username",
        "coach_notes",
        "feedback_to_user",
    )
    readonly_fields = ("submitted_at", "get_profile_details")
    # Quick inline editing for common workflow actions
    list_editable = ("review_call_completed", "status")
    inlines = [CallAttemptInline]  # Show call attempts in submission detail
    actions = [
        "bulk_approve_profiles",
        "bulk_reject_profiles",
        "bulk_request_revision",
        "bulk_assign_coach",
        "bulk_mark_call_completed",
        "bulk_expire_to_self_serve",
        "export_submissions_csv",
    ]
    fieldsets = (
        (
            "Profile Summary",
            {
                "fields": ("get_profile_details",),
                "description": _("Quick overview of the profile being reviewed"),
            },
        ),
        ("Submission Details", {"fields": ("profile", "coach", "status")}),
        (
            "Screening Call (During Review)",
            {
                "fields": (
                    "review_call_completed",
                    "review_call_date",
                    "review_call_notes",
                ),
                "description": _(
                    "Coach must complete screening call before approving profile"
                ),
            },
        ),
        ("Review", {"fields": ("coach_notes", "feedback_to_user")}),
        ("Timestamps", {"fields": ("submitted_at", "reviewed_at")}),
    )

    def get_changelist_form(self, request, **kwargs):
        # The changelist (list_editable) builds its own plain ModelForm and
        # ignores self.form — hand it the guarded form so inline status
        # edits can't reach "expired" either.
        kwargs.setdefault("form", ProfileSubmissionAdminForm)
        return super().get_changelist_form(request, **kwargs)

    def get_queryset(self, request):
        """
        Optimize queries with select_related for profile and coach FKs.
        Non-superuser coaches only see their own assigned submissions.
        """
        qs = super().get_queryset(request)
        qs = qs.select_related("profile__user", "coach__user")
        if not request.user.is_superuser:
            # Coaches see only submissions assigned to them
            qs = qs.filter(coach__user=request.user)
        return qs

    @admin.display(description=_("Profile"), ordering="profile__user__first_name")
    def get_profile_link(self, obj):
        """Clickable link to the profile"""
        url = reverse("crush_admin:crush_lu_crushprofile_change", args=[obj.profile.pk])
        name = obj.profile.user.get_full_name() or obj.profile.user.username
        return format_html(
            '<a href="{}" style="color: #9B59B6; font-weight: bold;">{}</a>', url, name
        )

    @admin.display(description=_("Email"), ordering="profile__user__email")
    def get_user_email(self, obj):
        """Display user's email"""
        return obj.profile.user.email

    @admin.display(description=_("Workflow"))
    def get_workflow_status(self, obj):
        """Display visual workflow badge"""
        now = timezone.now()
        cutoff_24h = now - timedelta(hours=24)

        if obj.status == "approved":
            return mark_safe(
                '<span style="background: #28a745; color: white; padding: 3px 8px; '
                'border-radius: 12px; font-size: 11px;">✅ Approved</span>'
            )
        elif obj.status == "rejected":
            return mark_safe(
                '<span style="background: #dc3545; color: white; padding: 3px 8px; '
                'border-radius: 12px; font-size: 11px;">❌ Rejected</span>'
            )
        elif obj.status == "revision":
            return mark_safe(
                '<span style="background: #17a2b8; color: white; padding: 3px 8px; '
                'border-radius: 12px; font-size: 11px;">🔄 Revision</span>'
            )
        elif obj.status == "pending":
            if not obj.coach:
                return mark_safe(
                    '<span style="background: #dc3545; color: white; padding: 3px 8px; '
                    'border-radius: 12px; font-size: 11px;">🚨 Needs Coach</span>'
                )
            elif obj.review_call_completed:
                return mark_safe(
                    '<span style="background: #28a745; color: white; padding: 3px 8px; '
                    'border-radius: 12px; font-size: 11px;">✅ Ready to Approve</span>'
                )
            elif obj.submitted_at < cutoff_24h:
                return mark_safe(
                    '<span style="background: #ffc107; color: #333; padding: 3px 8px; '
                    'border-radius: 12px; font-size: 11px;">⚠️ Awaiting Call</span>'
                )
            else:
                return mark_safe(
                    '<span style="background: #17a2b8; color: white; padding: 3px 8px; '
                    'border-radius: 12px; font-size: 11px;">🆕 New</span>'
                )
        return obj.get_status_display()

    get_workflow_status.short_description = _("Workflow")

    def get_pending_time(self, obj):
        """Display how long submission has been pending with color coding"""
        if obj.status != "pending":
            return mark_safe('<span style="color: #999;">-</span>')

        now = timezone.now()
        delta = now - obj.submitted_at
        days = delta.days
        hours = delta.seconds // 3600

        if days > 3:
            color = "#dc3545"
            text = f"{days} days"
        elif days > 0:
            color = "#ffc107"
            text = f"{days}d {hours}h"
        else:
            color = "#28a745"
            text = f"{hours}h"

        return format_html(
            '<span style="color: {}; font-weight: bold;">{}</span>', color, text
        )

    get_pending_time.short_description = _("Pending")
    get_pending_time.admin_order_field = "submitted_at"

    def get_profile_details(self, obj):
        """Display comprehensive profile details for review"""
        profile = obj.profile
        user = profile.user

        lang_flags = {"en": "🇬🇧", "de": "🇩🇪", "fr": "🇫🇷"}
        lang_flag = lang_flags.get(profile.preferred_language, "")
        lang_name = (
            profile.get_preferred_language_display()
            if hasattr(profile, "get_preferred_language_display")
            else profile.preferred_language
        )

        html = '<div style="background: #f8f9fa; padding: 15px; border-radius: 8px; margin-bottom: 10px;">'

        html += f'<h4 style="margin: 0 0 10px 0; color: #9B59B6;">{user.get_full_name() or user.username}</h4>'
        html += f'<p style="margin: 5px 0;"><strong>Email:</strong> {user.email}</p>'
        html += f'<p style="margin: 5px 0;"><strong>Age:</strong> {profile.age} | <strong>Gender:</strong> {profile.gender} | <strong>Language:</strong> {lang_flag} {lang_name}</p>'
        html += f'<p style="margin: 5px 0;"><strong>Location:</strong> {profile.location or "Not specified"}</p>'

        phone_status = "✅ Verified" if profile.phone_verified else "❌ Not verified"
        html += f'<p style="margin: 5px 0;"><strong>Phone:</strong> {profile.phone_number or "N/A"} ({phone_status})</p>'

        if profile.bio:
            html += '<p style="margin: 10px 0 5px 0;"><strong>Bio:</strong></p>'
            html += f'<p style="margin: 0; padding: 10px; background: white; border-radius: 4px;">{profile.bio[:500]}{"..." if len(profile.bio) > 500 else ""}</p>'

        if profile.interests:
            html += f'<p style="margin: 10px 0 5px 0;"><strong>Interests:</strong> {profile.interests}</p>'

        html += "</div>"

        return mark_safe(html)

    get_profile_details.short_description = _("Profile Details")

    @admin.action(description=_("Approve selected profiles (requires completed call)"))
    def bulk_approve_profiles(self, request, queryset):
        """Bulk approve profiles - only if screening call is completed"""
        now = timezone.now()
        approved_count = 0
        skipped_count = 0
        skipped_expired = 0
        skipped_underage = 0

        for submission in queryset.select_related("profile", "profile__user"):
            # Expired rows are terminal cleanup state — even with a completed
            # call, approval must not resurrect them (or flip the profile).
            if submission.status == "expired":
                skipped_expired += 1
                continue
            if not submission.review_call_completed:
                skipped_count += 1
                continue
            # Before the review row is closed as "approved": the profile
            # itself would be refused, leaving the two disagreeing.
            if submission.profile.verification_status != "verified" and is_underage(
                submission.profile
            ):
                skipped_underage += 1
                continue

            with transaction.atomic():
                submission.status = "approved"
                submission.reviewed_at = now
                submission.save()

                # An already verified member keeps their approval date and
                # method: only the review row is closed.
                newly_verified = _admin_approve_profile(submission.profile, now)
                approved_count += 1

            if not newly_verified:
                # Nothing changed for the member: no second approval email.
                continue
            try:
                notify_profile_approved(
                    user=submission.profile.user,
                    profile=submission.profile,
                    request=request,
                )
            except Exception:
                pass

        if approved_count > 0:
            django_messages.success(
                request, _("Approved %(count)s profile(s)") % {"count": approved_count}
            )
        _warn_about_skipped_minors(request, skipped_underage)
        if skipped_count > 0:
            django_messages.warning(
                request,
                _("Skipped %(count)s profile(s) - screening call not completed")
                % {"count": skipped_count},
            )
        if skipped_expired > 0:
            django_messages.warning(
                request,
                _(
                    "Skipped %(count)s expired submission(s) — closed out to "
                    "self-serve verification and no longer reviewable."
                )
                % {"count": skipped_expired},
            )

    @admin.action(description=_("Reject selected profiles"))
    def bulk_reject_profiles(self, request, queryset):
        """Bulk reject profiles"""
        now = timezone.now()
        count = 0
        skipped_expired = 0
        for submission in queryset.select_related("profile", "profile__user"):
            if submission.status == "expired":
                skipped_expired += 1
                continue
            with transaction.atomic():
                submission.status = "rejected"
                submission.reviewed_at = now
                submission.save()
                newly_rejected = _admin_revoke_profile(submission.profile, "rejected")
            count += 1
            if not newly_rejected:
                # Already rejected: the member was told the first time.
                continue
            try:
                notify_profile_rejected(
                    user=submission.profile.user,
                    profile=submission.profile,
                    feedback="",
                    request=request,
                )
            except Exception:
                pass
        django_messages.success(
            request, _("Rejected %(count)s profile(s)") % {"count": count}
        )
        if skipped_expired > 0:
            django_messages.warning(
                request,
                _(
                    "Skipped %(count)s expired submission(s) — closed out to "
                    "self-serve verification and no longer reviewable."
                )
                % {"count": skipped_expired},
            )

    @admin.action(description=_("Request revision for selected profiles"))
    def bulk_request_revision(self, request, queryset):
        """Request revision for profiles"""
        now = timezone.now()
        count = 0
        skipped_expired = 0
        skipped_verified = 0
        for submission in queryset.select_related("profile", "profile__user"):
            if submission.status == "expired":
                skipped_expired += 1
                continue
            # A verified member is not sent back for a revision from here.
            # The profile save used to undo the status change for them (it
            # forces "verified" while is_approved is set) while the review
            # row still flipped to "revision" and the member was emailed to
            # fix a profile that stayed approved. Reject or un-approve first.
            if submission.profile.verification_status == "verified":
                skipped_verified += 1
                continue
            with transaction.atomic():
                # Count a new revision cycle only. Retrying the action while
                # the member is still revising must preserve the current round.
                if submission.status != "revision":
                    submission.revision_round = (submission.revision_round or 0) + 1
                submission.status = "revision"
                submission.reviewed_at = now
                submission.save()
                _admin_revoke_profile(submission.profile, "incomplete")
                CrushProfile.objects.filter(pk=submission.profile_id).update(
                    completion_status="step4"  # legacy; remove after migration cleanup
                )
            count += 1
            try:
                notify_profile_revision(
                    user=submission.profile.user,
                    profile=submission.profile,
                    feedback="",
                    request=request,
                )
            except Exception:
                pass
        django_messages.success(
            request, _("Requested revision for %(count)s profile(s)") % {"count": count}
        )
        if skipped_verified > 0:
            django_messages.warning(
                request,
                _(
                    "Skipped %(count)s verified profile(s): a verified member "
                    "is not sent back for a revision. Reject the profile first."
                )
                % {"count": skipped_verified},
            )
        if skipped_expired > 0:
            django_messages.warning(
                request,
                _(
                    "Skipped %(count)s expired submission(s) — closed out to "
                    "self-serve verification and no longer reviewable."
                )
                % {"count": skipped_expired},
            )

    @admin.action(description=_("Auto-assign available coach"))
    def bulk_assign_coach(self, request, queryset):
        """Auto-assign coach to submissions without one, preferring language matches"""
        assigned_count = 0
        skipped_count = 0

        available_coaches = (
            CrushCoach.objects.filter(is_active=True)
            .annotate(
                active_reviews=Count(
                    "profilesubmission", filter=Q(profilesubmission__status="pending")
                )
            )
            .filter(active_reviews__lt=F("max_active_reviews"))
            .order_by("active_reviews")
        )

        if not available_coaches.exists():
            django_messages.error(request, "❌ No available coaches found")
            return

        coach_list = list(available_coaches)
        coach_index = 0

        for submission in queryset.filter(coach__isnull=True):
            # Try language-matching coach first
            user_languages = getattr(submission.profile, "event_languages", None) or []
            matched_coach = None
            if user_languages:
                for coach in coach_list:
                    coach_langs = coach.spoken_languages or []
                    if set(coach_langs) & set(user_languages):
                        matched_coach = coach
                        break

            if matched_coach:
                submission.coach = matched_coach
            else:
                submission.coach = coach_list[coach_index % len(coach_list)]
                coach_index += 1

            submission.save()
            assigned_count += 1

        skipped_count = queryset.filter(coach__isnull=False).count()

        if assigned_count > 0:
            django_messages.success(
                request,
                _("Assigned coach to %(count)s profile(s)") % {"count": assigned_count},
            )
        if skipped_count > 0:
            django_messages.info(
                request,
                _("Skipped %(count)s profile(s) - already have coach assigned")
                % {"count": skipped_count},
            )

    @admin.action(description=_("Mark screening call as completed"))
    def bulk_mark_call_completed(self, request, queryset):
        """Mark screening call as completed for selected submissions"""
        now = timezone.now()
        updated = queryset.update(review_call_completed=True, review_call_date=now)
        django_messages.success(
            request,
            _("Marked %(count)s screening call(s) as completed") % {"count": updated},
        )

    @admin.action(description=_("Export selected submissions to CSV"))
    def export_submissions_csv(self, request, queryset):
        """Export selected profile submissions to CSV with review details"""
        import csv
        from django.http import HttpResponse
        from datetime import datetime

        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="profile_submissions_{datetime.now().strftime("%Y%m%d_%H%M%S")}.csv"'
        )

        writer = csv.writer(response)
        writer.writerow(
            [
                "Profile Name",
                "Email",
                "Status",
                "Coach",
                "Call Completed",
                "Days Pending",
                "Submitted At",
                "Reviewed At",
                "Coach Notes",
                "Feedback",
            ]
        )

        for submission in queryset.select_related("profile__user", "coach__user"):
            profile = submission.profile
            user = profile.user
            coach_name = (
                submission.coach.user.get_full_name()
                if submission.coach
                else "Unassigned"
            )

            # Calculate days pending
            if submission.status == "pending":
                days_pending = (timezone.now() - submission.submitted_at).days
            else:
                days_pending = "-"

            writer.writerow(
                [
                    user.get_full_name() or user.username,
                    user.email,
                    submission.get_status_display(),
                    coach_name,
                    "Yes" if submission.review_call_completed else "No",
                    days_pending,
                    (
                        submission.submitted_at.strftime("%Y-%m-%d %H:%M")
                        if submission.submitted_at
                        else ""
                    ),
                    (
                        submission.reviewed_at.strftime("%Y-%m-%d %H:%M")
                        if submission.reviewed_at
                        else ""
                    ),
                    submission.coach_notes or "",
                    submission.feedback_to_user or "",
                ]
            )

        django_messages.success(
            request,
            _("Exported %(count)s submission(s) to CSV.") % {"count": queryset.count()},
        )
        return response

    @admin.action(description=_("Expire (route to self-serve verification)"))
    def bulk_expire_to_self_serve(self, request, queryset):
        """Close stale coach-review submissions; the user keeps their pending
        profile and gets the self-serve LuxID/event verification flow instead.
        Same transition as the expire_stale_submissions management command."""
        now = timezone.now()
        expired_count = 0
        skipped_status = 0
        skipped_protected = 0
        skipped_sibling = 0
        with transaction.atomic():
            # Lock the rows first: the self-booking flow takes a
            # select_for_update() on the submission before creating its
            # booked slot, so evaluating the guards under the same lock
            # closes the window where a booking commits between the
            # exists() check and the status save.
            submissions = list(
                ProfileSubmission.objects.filter(
                    pk__in=queryset.values("pk")
                ).select_for_update()
            )
            expirable = []
            for submission in submissions:
                if submission.status not in ("pending", "recontact_coach"):
                    skipped_status += 1
                    continue
                # Same safety guards as the management command: paused
                # submissions have their own reactivation story, a completed
                # screening call puts the row on the "Ready to Approve" path,
                # and a booked slot that hasn't ended yet means a coach call
                # is scheduled or in progress right now (slots stay 'booked'
                # until completed, so test end_at, not start_at).
                if (
                    submission.is_paused
                    or submission.review_call_completed
                    or submission.booked_slots.filter(
                        status="booked", end_at__gte=now
                    ).exists()
                ):
                    skipped_protected += 1
                    continue
                expirable.append(submission)
            # Sibling guard (same rule as the command): if the profile keeps
            # another live pending/recontact row after this run — unselected
            # or protected above — expiring this row could make it the
            # profile's latest and the expired-latest invariant would hide
            # the surviving review.
            expirable_pks = {s.pk for s in expirable}
            for submission in expirable:
                if (
                    ProfileSubmission.objects.filter(
                        profile_id=submission.profile_id,
                        status__in=("pending", "recontact_coach"),
                    )
                    .exclude(pk__in=expirable_pks)
                    .exists()
                ):
                    skipped_sibling += 1
                    continue
                previous = submission.status
                submission.status = "expired"
                submission.log_system_action(
                    "expired_to_self_serve",
                    actor=f"admin:{request.user.pk}",
                    previous_status=previous,
                )
                submission.save(update_fields=["status", "system_actions"])
                expired_count += 1
        if expired_count:
            django_messages.success(
                request,
                _("Expired %(count)s submission(s) — users now verify self-serve.")
                % {"count": expired_count},
            )
        if skipped_status:
            django_messages.warning(
                request,
                _("Skipped %(count)s submission(s) not in pending/recontact status.")
                % {"count": skipped_status},
            )
        if skipped_protected:
            django_messages.warning(
                request,
                _(
                    "Skipped %(count)s submission(s) that are paused, have a "
                    "completed screening call, or hold a future booked "
                    "screening call."
                )
                % {"count": skipped_protected},
            )
        if skipped_sibling:
            django_messages.warning(
                request,
                _(
                    "Skipped %(count)s submission(s) whose profile keeps "
                    "another live review row — expiring them could hide it."
                )
                % {"count": skipped_sibling},
            )


class CoachSessionAdmin(admin.ModelAdmin):
    list_display = (
        "coach",
        "user",
        "session_type",
        "scheduled_at",
        "completed_at",
        "created_at",
    )
    list_filter = ("session_type", "scheduled_at", "completed_at")
    search_fields = ("coach__user__username", "user__username", "notes")
    autocomplete_fields = ["user"]
    readonly_fields = ("created_at",)

    def get_queryset(self, request):
        """Optimize queries with select_related for coach and user FKs"""
        qs = super().get_queryset(request)
        return qs.select_related("coach__user", "user")


class ScreeningSlotAdmin(admin.ModelAdmin):
    """Admin for hybrid-coach screening-call slots."""

    list_display = ("coach", "start_at", "end_at", "status", "submission", "created_at")
    list_filter = ("status", "coach", "start_at")
    search_fields = (
        "coach__user__username",
        "coach__user__email",
        "submission__profile__user__username",
    )
    autocomplete_fields = ["coach", "submission"]
    readonly_fields = ("created_at", "updated_at")
    date_hierarchy = "start_at"

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("coach__user", "submission__profile__user")


# ============================================================================
# PROXY MODELS FOR SEGMENTED PROFILE VIEWS
# ============================================================================
# These proxy models create separate sidebar entries for common profile segments.
# No migrations needed — they reuse the CrushProfile table.


class ApprovedProfile(CrushProfile):
    class Meta:
        proxy = True
        verbose_name = "Approved Profile"
        verbose_name_plural = "Approved Profiles"


class AwaitingReviewProfile(CrushProfile):
    class Meta:
        proxy = True
        verbose_name = "Awaiting Review Profile"
        verbose_name_plural = "Awaiting Review Profiles"


class IncompleteProfile(CrushProfile):
    class Meta:
        proxy = True
        verbose_name = "Incomplete Profile"
        verbose_name_plural = "Incomplete Profiles"


class ApprovedProfileAdmin(CrushProfileAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request).filter(verification_status="verified")

    def has_add_permission(self, request):
        return False


class AwaitingReviewProfileAdmin(CrushProfileAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request).filter(verification_status="pending")

    def has_add_permission(self, request):
        return False


class IncompleteProfileAdmin(CrushProfileAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request).filter(verification_status="incomplete")

    def has_add_permission(self, request):
        return False


# ============================================================================
# PROXY MODELS FOR PROFILE SUBMISSION SEGMENTATION
# ============================================================================


class CompletedSubmission(ProfileSubmission):
    class Meta:
        proxy = True
        verbose_name = "Completed Submission"
        verbose_name_plural = "Completed Submissions"


class InProcessSubmission(ProfileSubmission):
    class Meta:
        proxy = True
        verbose_name = "In-Process Submission"
        verbose_name_plural = "In-Process Submissions"


class CompletedSubmissionAdmin(ProfileSubmissionAdmin):
    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(
                status__in=["approved", "rejected"],
            )
        )

    def has_add_permission(self, request):
        return False


class InProcessSubmissionAdmin(ProfileSubmissionAdmin):
    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .filter(
                status__in=["pending", "revision", "recontact_coach"],
            )
        )

    def has_add_permission(self, request):
        return False


# ============================================================================
# PROXY MODELS FOR PROFILE STATUS SIDEBAR ENTRIES
# ============================================================================


class PendingReviewProfile(CrushProfile):
    class Meta:
        proxy = True
        verbose_name = "Pending Review Profile"
        verbose_name_plural = "Pending Review Profiles"


class RevisionNeededProfile(CrushProfile):
    class Meta:
        proxy = True
        verbose_name = "Revision Needed Profile"
        verbose_name_plural = "Revision Needed Profiles"


class RecontactCoachProfile(CrushProfile):
    class Meta:
        proxy = True
        verbose_name = "Recontact Coach Profile"
        verbose_name_plural = "Recontact Coach Profiles"


class RejectedProfile(CrushProfile):
    class Meta:
        proxy = True
        verbose_name = "Rejected Profile"
        verbose_name_plural = "Rejected Profiles"


# The three legacy coach-review segments read the member's *latest*
# submission, as `ProfileSubmission.latest_for_profile` does. Matching any row
# with the status listed a member once per matching row, kept listing members
# whose newer row had moved on, and kept listing members that LuxID or an
# event door has since verified (neither path creates a submission).


class PendingReviewProfileAdmin(CrushProfileAdmin):
    """Legacy coach-review queue: the latest submission awaits a coach.

    Not ``AwaitingReviewProfile`` (every profile pending verification): since
    the July 2026 pivot a pending submission exists only once a member
    resubmits a pre-pivot revision or recontact request.
    """

    def get_queryset(self, request):
        return in_legacy_review_state(super().get_queryset(request), "pending")

    def has_add_permission(self, request):
        return False


class RevisionNeededProfileAdmin(CrushProfileAdmin):
    def get_queryset(self, request):
        return in_legacy_review_state(super().get_queryset(request), "revision")

    def has_add_permission(self, request):
        return False


class RecontactCoachProfileAdmin(CrushProfileAdmin):
    def get_queryset(self, request):
        return in_legacy_review_state(super().get_queryset(request), "recontact_coach")

    def has_add_permission(self, request):
        return False


class RejectedProfileAdmin(CrushProfileAdmin):
    def get_queryset(self, request):
        # The profile's own decision. A submission row only ever recorded a
        # coach-review verdict, and members who joined after the July 2026
        # pivot never have one.
        return super().get_queryset(request).filter(verification_status="rejected")

    def has_add_permission(self, request):
        return False


class PremiumMembershipAdmin(admin.ModelAdmin):
    """Manage premium membership requests; confirm payment assigns the coach."""

    list_display = (
        "user",
        "coach",
        "status",
        "payment_confirmed",
        "payment_date",
        "created_at",
    )
    list_select_related = ["user", "coach__user"]
    list_filter = ("status", "payment_confirmed")
    search_fields = (
        "user__email",
        "user__username",
        "coach__user__first_name",
        "coach__user__last_name",
    )
    raw_id_fields = ("user", "coach")
    readonly_fields = (
        "payment_date",
        "confirmed_by",
        "ended_at",
        "created_at",
        # Written by the Mollie checkout and webhook only (views_mollie).
        "mollie_customer_id",
        "mollie_mandate_id",
    )
    actions = ("confirm_payment", "end_membership")

    def get_readonly_fields(self, request, obj=None):
        # Once a row exists its status moves only through the actions: a plain
        # edit would skip what confirm() and cancel_active() do (the billing
        # period, the coach, and ended_at, which the weekly KPI reads).
        fields = super().get_readonly_fields(request, obj)
        return fields if obj is None else (*fields, "status")

    @admin.action(description=_("End membership (the member keeps their coach)"))
    def end_membership(self, request, queryset):
        """End active memberships through ``cancel_active`` and cancel pending
        requests that never published a checkout.

        The payment record stays: the member held Premium until now, so the
        weekly KPI keeps counting the weeks before ``ended_at``. A refund is
        recorded by the SumUp reconciliation, which clears it.

        The member keeps the coach they chose, as when a membership runs out
        (owner decision, 2026-12-13). To take the coach away as well, clear
        "Assigned coach" on the member's Crush profile.
        """
        from crush_lu.models import PaymentTransaction
        from crush_lu.views_payments import _lock_premium_checkout_state

        ended = 0
        errors = []
        for membership in queryset.select_related("user"):
            with transaction.atomic():
                # Lock order as in confirm_payment: payments -> membership,
                # then cancel_active() takes the profile.
                locked, _open = _lock_premium_checkout_state(membership.pk, set())
                if locked is None:
                    continue
                if locked.status == "active":
                    ended += locked.cancel_active(
                        reason=f"ended by staff ({request.user})",
                        keep_payment_record=True,
                    )
                elif locked.status == "pending":
                    # A checkout may still be captured; the member's own
                    # cancel settles it with SumUp first, so leave it to them.
                    if PaymentTransaction.objects.filter(
                        premium_membership_id=locked.pk
                    ).exists():
                        errors.append(
                            f"{membership.user}: has a checkout; settle it "
                            "before cancelling"
                        )
                        continue
                    ended += locked.cancel(by_user=request.user)
        if ended:
            django_messages.success(
                request,
                _("Ended %(count)s membership(s).") % {"count": ended},
            )
        for err in errors:
            django_messages.error(request, err)

    @admin.action(description=_("Confirm payment & assign coach"))
    def confirm_payment(self, request, queryset):
        from crush_lu.views_payments import _lock_premium_checkout_state

        confirmed = 0
        errors = []
        for membership in queryset.select_related("coach", "user"):
            if membership.status == "active":
                continue
            try:
                with transaction.atomic():
                    # #925: payments -> membership, the order capture and
                    # checkout lock in. A capture opening a case on this
                    # membership either committed first (seen below) or
                    # waits for this confirmation.
                    _lock_premium_checkout_state(membership.pk, set())
                    # A captured payment awaiting recovery is applied through
                    # its case, which records the resolution the refund sweep
                    # reads.
                    if PremiumPaymentRecoveryCase.objects.filter(
                        premium_membership=membership,
                        status=PremiumPaymentRecoveryCase.Status.OPEN,
                    ).exists():
                        errors.append(
                            f"{membership.user}: open payment recovery case; "
                            "apply or resolve it there"
                        )
                        continue
                    membership.confirm(by_user=request.user)
                confirmed += 1
            except CrushProfile.DoesNotExist:
                errors.append(f"{membership.user}: no profile")
            except ValueError as exc:
                errors.append(f"{membership.user}: {exc}")
        if confirmed:
            django_messages.success(
                request,
                _("Confirmed %(count)s membership(s) and assigned coaches.")
                % {"count": confirmed},
            )
        for err in errors:
            django_messages.error(request, err)


class CallAttemptAdmin(admin.ModelAdmin):
    """
    📞 CALL ATTEMPT LOG

    Standalone audit trail of verification calls / SMS / WhatsApp attempts
    (the inline on ProfileSubmission only shows one submission at a time).
    Useful for debugging phone verification issues across all users.
    """

    list_display = (
        "attempt_date",
        "get_target_user",
        "coach",
        "result",
        "failure_reason",
        "event",
    )
    list_select_related = [
        "profile__user",
        "submission__profile__user",
        "coach__user",
        "logged_by",
        "event",
    ]
    list_filter = ("result", "failure_reason", "attempt_date")
    search_fields = (
        "profile__user__username",
        "profile__user__email",
        "submission__profile__user__username",
        "submission__profile__user__email",
        "coach__user__username",
        "notes",
    )
    # Fully read-only audit surface: corrections to result/notes happen via
    # the CallAttemptInline on ProfileSubmission, the workflow's own surface.
    readonly_fields = (
        "submission",
        "profile",
        "attempt_date",
        "result",
        "failure_reason",
        "notes",
        "coach",
        "logged_by",
        "event",
        "real_person_check",
    )
    date_hierarchy = "attempt_date"
    list_per_page = 50

    def get_queryset(self, request):
        # Real-person check attempts carry the checking coach's private notes,
        # which coach_member_overview hides too; only superusers, who oversee
        # the checks themselves, see them here. Filtering the queryset also
        # hides them from search and 404s their change page.
        # Spec: ai-memory-hub/specs/2026-10-24-crush-connect-real-person-check.md
        qs = super().get_queryset(request)
        if not request.user.is_superuser:
            qs = qs.filter(real_person_check__isnull=True)
        return qs

    @admin.display(description=_("User"))
    def get_target_user(self, obj):
        profile = obj.profile or (obj.submission.profile if obj.submission else None)
        if profile:
            return profile.user.get_full_name() or profile.user.username
        return "—"

    def has_add_permission(self, request):
        # Attempts are logged by the coach call workflow, not created by hand.
        return False

    def has_delete_permission(self, request, obj=None):
        # Preserve the verification audit trail (matches CallAttemptInline's
        # can_delete = False); rows are only removed by app-level cascades.
        return False
