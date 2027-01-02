"""Staff API for partners (``hub.Location``), their offers and onboarding.

Spec: ai-memory-hub/specs/2026-10-01-hub-partner-and-offers.md
"""

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Case, Count, F, Q, When
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Location, PartnerOffer, PartnerOnboardingStep
from .partner_services import build_event_prefill
from .serializers_partners import (
    LocationSerializer,
    OnboardingStepSerializer,
    OnboardingUpdateSerializer,
    PartnerOfferSerializer,
)


def _partners():
    return Location.objects.select_related("claimed_by").prefetch_related(
        "contacts", "offers", "onboarding_steps"
    )


def _user_display_name(user):
    if not user:
        return ""
    return user.get_full_name().strip() or user.get_username()


def _owns_legacy_name(user, owner):
    # A short label must identify one staff account, including collisions
    # with another person's username or full name. Never guess on ambiguity.
    label = owner.casefold()
    matches = [
        staff.pk
        for staff in get_user_model().objects.filter(is_staff=True)
        if label
        in {
            staff.get_username().casefold(),
            staff.get_full_name().strip().casefold(),
            staff.first_name.strip().casefold(),
        }
    ]
    return matches == [user.pk]


def _partner_page(request, qs):
    params = request.query_params
    claimed = Q(claimed_by__isnull=False) | ~Q(account_manager="")
    stages = dict(
        qs.order_by().values_list("partnership_stage").annotate(n=Count("pk"))
    )
    metrics = qs.aggregate(
        claimedTotal=Count("pk", filter=claimed),
        unclaimedProspects=Count(
            "pk", filter=Q(partnership_stage="Prospect") & ~claimed
        ),
    )
    if params.get("stage", "all") != "all":
        qs = qs.filter(partnership_stage=params["stage"])
    claims = {
        "mine": Q(claimed_by=request.user),
        "claimed": claimed,
        "unclaimed": ~claimed,
    }
    counts = qs.aggregate(
        all=Count("pk"), **{k: Count("pk", filter=v) for k, v in claims.items()}
    )
    if params.get("claim") in claims:
        qs = qs.filter(claims[params["claim"]])
    if params.get("canton", "all") != "all":
        qs = qs.filter(canton=params["canton"])
    for term in params.get("search", "").strip()[:200].split()[:10]:
        match = Q()
        for field in (
            "name",
            "city",
            "address_town",
            "address",
            "account_manager",
            "tags",
            "notes",
            "claimed_by__first_name",
            "claimed_by__last_name",
        ):
            match |= Q(**{field + "__icontains": term})
        qs = qs.filter(match)
    stage_order = Case(
        *(
            When(partnership_stage=value, then=i)
            for i, value in enumerate(
                ["Active", "Negotiating", "Prospect", "Paused", "Archived"]
            )
        ),
        default=5,
    )
    order = {"stage": [stage_order], "capacity": ["-max_capacity"], "name": []}.get(
        params.get("sort"), [F("next_action_date").asc(nulls_last=True), stage_order]
    )
    page = Paginator(qs.order_by(*order, "name", "pk"), 48).get_page(params["page"])
    return page.object_list, {
        "page": page.number,
        "count": page.paginator.count,
        "stages": stages,
        "claims": counts,
        "metrics": metrics,
    }


class PartnersView(generics.ListCreateAPIView):
    permission_classes = [IsAdminUser]
    serializer_class = LocationSerializer

    def get_queryset(self):
        return _partners()

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        if request.query_params.get("fields") == "names":
            return Response(
                {
                    "items": [
                        {"id": str(pk), "name": name}
                        for pk, name in qs.values_list("pk", "name")
                    ]
                }
            )
        # Older clients still expect the complete list without page parameters.
        meta = {}
        if "page" in request.query_params:
            qs, meta = _partner_page(request, qs)
        return Response({"items": self.get_serializer(qs, many=True).data, **meta})

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        location = serializer.save()
        # Re-read through the prefetching queryset so the response is complete.
        output = self.get_serializer(_partners().get(pk=location.pk))
        return Response(output.data, status=status.HTTP_201_CREATED)


class PartnerDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAdminUser]
    serializer_class = LocationSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _partners()

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        serializer = self.get_serializer(
            self.get_object(), data=request.data, partial=partial
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        # ``get_object`` prefetched before the write; read again for fresh data.
        return Response(
            self.get_serializer(self.get_queryset().get(pk=kwargs["pk"])).data
        )

    def destroy(self, request, *args, **kwargs):
        partner = self.get_object()
        # Payments and member-facing Connect coffee dates point at a partner
        # with SET_NULL: deleting one blanks the venue on scheduled and past
        # coffee dates (``propose_venue`` leaves the custom name empty for a
        # partner venue) and erases the payment link. Steer to Archived.
        if (
            partner.payments_out.exists()
            or partner.connect_coffee_dates.exists()
            or partner.meetup_events.exists()
            or PartnerOffer.objects.filter(
                location=partner, meetup_events__isnull=False
            ).exists()
        ):
            return Response(
                {
                    "detail": "This partner is referenced by events, payments or "
                    "Connect coffee dates. Set its stage to Archived instead of deleting it."
                },
                status=status.HTTP_409_CONFLICT,
            )
        try:
            # Catch outside the atomic block so both statement-time and
            # deferred commit-time FK failures roll back the whole deletion.
            with transaction.atomic():
                partner.delete()
        except (ProtectedError, IntegrityError):
            # A reference may have been created after the collector's checks.
            return Response(
                {"detail": "This partner is referenced. Archive it instead."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class PartnerOffersView(generics.ListCreateAPIView):
    permission_classes = [IsAdminUser]
    serializer_class = PartnerOfferSerializer

    def get_partner(self):
        if not hasattr(self, "_partner"):
            self._partner = get_object_or_404(Location, pk=self.kwargs["pk"])
        return self._partner

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "partner": self.get_partner()}

    def get_queryset(self):
        return PartnerOffer.objects.filter(location_id=self.get_partner().pk)

    def list(self, request, *args, **kwargs):
        serializer = self.get_serializer(self.get_queryset(), many=True)
        return Response({"items": serializer.data})

    def perform_create(self, serializer):
        serializer.save(location=self.get_partner())


class PartnerOfferDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAdminUser]
    serializer_class = PartnerOfferSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]
    lookup_url_kwarg = "offer_pk"

    def get_queryset(self):
        return PartnerOffer.objects.filter(location_id=self.kwargs["pk"])

    def destroy(self, request, *args, **kwargs):
        offer = self.get_object()
        if offer.meetup_events.exists():
            return Response(
                {
                    "detail": "This offer is referenced by events. Deactivate it instead."
                },
                status=status.HTTP_409_CONFLICT,
            )
        try:
            with transaction.atomic():
                offer.delete()
        except (ProtectedError, IntegrityError):
            return Response(
                {"detail": "This offer is referenced. Deactivate it instead."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class OfferEventDraftView(APIView):
    """A ``MeetupEvent``-shaped prefill for an offer. Creates nothing."""

    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        offer = get_object_or_404(
            PartnerOffer.objects.select_related("location"), pk=pk
        )
        return Response(build_event_prefill(offer))


def _onboarding_payload(partner):
    rows = {
        step.key: step for step in partner.onboarding_steps.select_related("done_by")
    }
    items = []
    for key, label in PartnerOnboardingStep.Key.choices:
        step = rows.get(key)
        done_by = ""
        if step and step.done_by:
            done_by = (
                step.done_by.get_full_name().strip() or step.done_by.get_username()
            )
        items.append(
            {
                "key": key,
                "label": label,
                "done": bool(step and step.done_at),
                "doneAt": step.done_at if step else None,
                "doneBy": done_by,
                "notes": step.notes if step else "",
            }
        )
    return OnboardingStepSerializer(items, many=True).data


class PartnerOnboardingView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        partner = get_object_or_404(Location, pk=pk)
        return Response({"items": _onboarding_payload(partner)})

    @transaction.atomic
    def patch(self, request, pk):
        partner = get_object_or_404(Location, pk=pk)
        serializer = OnboardingUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        for change in serializer.validated_data["steps"]:
            step, _ = PartnerOnboardingStep.objects.get_or_create(
                location=partner, key=change["key"]
            )
            if "notes" in change:
                step.notes = change["notes"]
            if "done" in change:
                already_done = step.done_at is not None
                if change["done"] and not already_done:
                    step.done_at = timezone.now()
                    step.done_by = request.user
                elif not change["done"]:
                    step.done_at = None
                    step.done_by = None
            step.save()
        return Response({"items": _onboarding_payload(partner)})


class PartnerClaimView(APIView):
    """Atomic venue claim/release endpoint so Crush Coaches do not collide.

    Spec: ai-memory-hub/specs/2026-11-12-crush-hub-venue-extraction-and-claiming.md
    """

    permission_classes = [IsAdminUser]

    @transaction.atomic
    def post(self, request, pk):
        partner = get_object_or_404(
            Location.objects.select_for_update(of=("self",)), pk=pk
        )
        # Only a JSON object can carry ``force``; a list or scalar body must
        # not reach ``.get()`` (that raised AttributeError, a 500).
        body = request.data if isinstance(request.data, dict) else {}
        force = bool(request.user.is_superuser and body.get("force") is True)
        coach_name = _user_display_name(request.user)

        if (
            partner.claimed_by_id is not None
            and partner.claimed_by_id != request.user.id
            and not force
        ):
            claimer_name = (
                _user_display_name(partner.claimed_by)
                or partner.account_manager
                or "another coach"
            )
            return Response(
                {
                    "detail": f"This venue has already been claimed by {claimer_name}.",
                    "claimedById": str(partner.claimed_by_id),
                    "claimedByName": claimer_name,
                },
                status=status.HTTP_409_CONFLICT,
            )

        legacy_owner = (partner.account_manager or "").strip()
        if (
            partner.claimed_by_id is None
            and legacy_owner
            and not _owns_legacy_name(request.user, legacy_owner)
            and not force
        ):
            return Response(
                {
                    "detail": f"This venue is already assigned to {legacy_owner}.",
                    "claimedByName": legacy_owner,
                },
                status=status.HTTP_409_CONFLICT,
            )

        # Re-claiming your own venue keeps the first claim time, so "claimed
        # since" stays true; a new owner (or a force-claim) starts a new one.
        if partner.claimed_by_id != request.user.id or partner.claimed_at is None:
            partner.claimed_at = timezone.now()
        partner.claimed_by = request.user
        partner.account_manager = coach_name
        partner.save(
            update_fields=["claimed_by", "claimed_at", "account_manager", "updated_at"]
        )

        refreshed = _partners().get(pk=partner.pk)
        return Response(
            LocationSerializer(refreshed, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )

    @transaction.atomic
    def delete(self, request, pk):
        partner = get_object_or_404(
            Location.objects.select_for_update(of=("self",)), pk=pk
        )
        legacy_owner = (partner.account_manager or "").strip()

        if (
            partner.claimed_by_id is not None
            and partner.claimed_by_id != request.user.id
            and not request.user.is_superuser
        ):
            return Response(
                {
                    "detail": "Only the assigned coach or an administrator can release this venue."
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        if (
            partner.claimed_by_id is None
            and legacy_owner
            and not _owns_legacy_name(request.user, legacy_owner)
            and not request.user.is_superuser
        ):
            return Response(
                {
                    "detail": "Only the assigned coach or an administrator can release this venue."
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        partner.claimed_by = None
        partner.claimed_at = None
        partner.account_manager = ""
        partner.save(
            update_fields=["claimed_by", "claimed_at", "account_manager", "updated_at"]
        )

        refreshed = _partners().get(pk=partner.pk)
        return Response(
            LocationSerializer(refreshed, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )
