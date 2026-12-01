"""Coach Panel admin for the founders' campaign (/founders/).

Staff edit the goal, the dates and every tier here (names, prices, perks,
place limits). Contributions are read-only: they are created by the
checkout and settled by Mollie; a refund is made in the Mollie dashboard and
the webhook takes the contribution off the totals, the wall and the badge.
"""

from django.contrib import admin
from modeltranslation.admin import TranslationAdmin, TranslationTabularInline

from crush_lu.models.founders import FounderTier


class FounderTierInline(TranslationTabularInline):
    model = FounderTier
    extra = 0
    fields = (
        "sort_order",
        "name",
        "price",
        "perks",
        "places_limit",
        "premium_months_after_launch",
        "includes_coach_place",
        "is_partner_tier",
        "is_active",
    )


class FounderCampaignAdmin(TranslationAdmin):
    list_display = (
        "name",
        "goal_amount",
        "raised",
        "founders",
        "starts_at",
        "ends_at",
        "is_published",
        "accepting_contributions",
    )
    readonly_fields = ("raised", "founders", "created_at", "updated_at")
    inlines = [FounderTierInline]
    fieldsets = (
        (None, {"fields": ("name", "goal_amount", "starts_at", "ends_at")}),
        (
            "Seller",
            {
                "fields": ("seller_name", "seller_details", "vat_note"),
                "description": (
                    "Shown on the page and the receipt. The checkout refuses "
                    "while the seller name is empty."
                ),
            },
        ),
        (
            "Switches",
            {
                "fields": ("is_published", "accepting_contributions"),
                "description": (
                    "Published: members see /founders/ (unpublished, only "
                    "staff see a preview). Accepting contributions: members "
                    "can pay, once a seller is named and between the dates. "
                    "Do not accept contributions on production before Tom "
                    "has approved the campaign terms."
                ),
            },
        ),
        ("Totals", {"fields": ("raised", "founders")}),
        ("Record", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    @admin.display(description="Raised (EUR, paid)")
    def raised(self, obj):
        return obj.totals()[0] if obj.pk else "-"

    @admin.display(description="Founders")
    def founders(self, obj):
        return obj.totals()[1] if obj.pk else "-"


class FounderContributionAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "user",
        "tier",
        "amount",
        "payment_status",
        "premium_coach",
        "show_on_wall",
        "wall_name",
    )
    list_filter = ("campaign", "tier", "payment__status", "show_on_wall")
    search_fields = (
        "user__email",
        "user__first_name",
        "wall_name",
        "payment__transaction_reference",
    )
    readonly_fields = (
        "campaign",
        "tier",
        "user",
        "amount",
        "payment",
        "payment_status",
        "premium_membership",
        "premium_coach",
        "created_at",
    )
    # Staff may correct the wall entry (a typo, a member asking to be taken
    # off); everything else is the record of a sale.
    fields = readonly_fields + ("show_on_wall", "wall_name")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Payment", ordering="payment__status")
    def payment_status(self, obj):
        return obj.payment.get_status_display()

    @admin.display(description="Premium coach")
    def premium_coach(self, obj):
        membership = obj.premium_membership
        if membership is None:
            return "-"
        if membership.coach_id is None:
            return "Waiting for a coach"
        return membership.coach

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related(
                "user", "tier", "payment", "campaign", "premium_membership__coach__user"
            )
        )
