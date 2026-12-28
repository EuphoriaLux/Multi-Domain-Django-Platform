import logging

from allauth.account.decorators import verified_email_required
from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.storage import storages
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.csp import CSP
from django.views.decorators.cache import never_cache
from django.views.decorators.csp import csp_override
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from powerup_identity import services as identity

from .models import POLICY_VERSION, MaxLookingConsent, Photo
from .photos import Upload, key, save_photo

logger = logging.getLogger(__name__)


class Agreement(forms.Form):
    version = forms.ChoiceField(
        choices=[(POLICY_VERSION, POLICY_VERSION)],
        initial=POLICY_VERSION,
        widget=forms.HiddenInput,
    )
    adult = forms.BooleanField(label="I confirm I am at least 18 years old.")
    agree = forms.BooleanField(
        label="I agree to the MaxLooking beta terms and acknowledge the privacy notice."
    )


@require_safe
def home(request):
    if request.user.is_authenticated:
        return redirect("profile")
    return render(request, "maxlooking/home.html")


@never_cache
@require_safe
@csp_override(
    {
        "default-src": [CSP.NONE],
        "base-uri": [CSP.NONE],
        "connect-src": [CSP.NONE],
        "frame-ancestors": [CSP.NONE],
        "font-src": [CSP.SELF],
        "script-src": [CSP.SELF],
        "style-src": [CSP.SELF],
        "img-src": [CSP.SELF, "blob:"],
        "form-action": [CSP.SELF],  # The signed-in header has a logout form.
    }
)
def compare(request):
    """Local files are handled only by the browser. There is no upload endpoint."""
    response = render(request, "maxlooking/compare.html")
    response["X-Robots-Tag"] = "noindex, noarchive"
    response["Referrer-Policy"] = "same-origin"
    return response


def open_periods(user):
    return MaxLookingConsent.objects.filter(user=user, withdrawn_at__isnull=True)


@transaction.atomic
def change_membership(user, *, join):
    # Serialize even first-time accepts, where there is no consent row to lock yet.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    current = open_periods(user)
    if join and current.filter(policy_version=POLICY_VERSION).exists():
        return
    current.update(withdrawn_at=timezone.now())
    if not join:
        Photo.objects.filter(owner=user).delete()
    if join:
        MaxLookingConsent.objects.create(user=user, policy_version=POLICY_VERSION)


@never_cache
@verified_email_required
@require_http_methods(["GET", "POST"])
def consent(request):
    form = Agreement(request.POST if request.method == "POST" else None)
    if form.is_valid():
        change_membership(request.user, join=True)
        return redirect("profile")
    return render(
        request,
        "maxlooking/consent.html",
        {
            "form": form,
            "version": POLICY_VERSION,
            "existing": open_periods(request.user).exists(),
        },
    )


@never_cache
@verified_email_required
@require_safe
def profile(request):
    membership = (
        identity.maxlooking_membership(request.user)
        if identity.enabled()
        else open_periods(request.user).filter(policy_version=POLICY_VERSION).first()
    )
    if not membership:
        return redirect("consent")
    from .social import link_options

    return render(
        request,
        "maxlooking/profile.html",
        {
            "membership": membership,
            "moderator": can_moderate(request.user),
            "links": link_options(request),
        },
    )


@never_cache
@verified_email_required
@require_POST
def withdraw(request):
    if identity.enabled():
        identity.leave_current_platform(request, identity.Platform.MAXLOOKING)
    else:
        change_membership(request.user, join=False)
    return redirect("consent")


def can_moderate(user):
    return user.is_staff and user.has_perm("maxlooking.moderate_photo")


def pending_for(user):
    if not can_moderate(user):
        raise PermissionDenied
    return Photo.objects.filter(
        status=Photo.Status.PENDING,
        owner__is_active=True,
        owner__maxlookingconsent__withdrawn_at__isnull=True,
        owner__maxlookingconsent__policy_version=POLICY_VERSION,
    ).exclude(owner=user)


def active(user):
    if identity.enabled():
        return identity.has_membership(user, identity.Platform.MAXLOOKING)
    return open_periods(user).filter(policy_version=POLICY_VERSION).exists()


@never_cache
@verified_email_required
@require_http_methods(["GET", "POST"])
def gallery(request):
    if not active(request.user):
        return redirect("consent")
    enabled = getattr(storages["maxlooking_private"], "configured", True)
    form = (
        Upload(request.POST, request.FILES)
        if enabled and request.method == "POST"
        else Upload()
    )
    if form.is_valid():
        try:
            save_photo(request.user, form.cleaned_data["photo"])
        except forms.ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("gallery")
    return render(
        request,
        "maxlooking/gallery.html",
        {
            "enabled": enabled,
            "form": form,
            "photos": Photo.objects.filter(owner=request.user).order_by("-created_at"),
        },
    )


@never_cache
@verified_email_required
@require_safe
def image(request, photo_id):
    photo = get_object_or_404(Photo, pk=photo_id)
    if photo.owner_id == request.user.pk:
        if not active(request.user):
            raise Http404
    elif (
        not can_moderate(request.user)
        or not pending_for(request.user).filter(pk=photo_id).exists()
    ):
        raise Http404
    try:
        with storages["maxlooking_private"].open(key(photo_id)) as content:
            response = HttpResponse(content.read(), content_type="image/jpeg")
    except Exception:
        logger.exception("MaxLooking photo read unavailable")
        return HttpResponse(status=503)
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Robots-Tag"] = "noindex, noarchive"
    return response


@never_cache
@verified_email_required
@require_POST
def delete_photo(request, photo_id):
    photo = get_object_or_404(Photo, pk=photo_id, owner=request.user)
    photo.delete()
    return redirect("gallery")


@never_cache
@verified_email_required
@require_safe
def moderation(request):
    photos = pending_for(request.user).order_by("created_at")[:12]
    return render(
        request,
        "maxlooking/moderation.html",
        {"photos": photos, "reasons": Photo.Reason.choices},
    )


@never_cache
@verified_email_required
@require_POST
def decide(request, photo_id):
    pending = pending_for(request.user)
    decision = request.POST.get("decision")
    if decision == "approve":
        status, reason = Photo.Status.APPROVED, ""
    elif decision in Photo.Reason.values:
        status, reason = Photo.Status.REJECTED, decision
    else:
        return HttpResponse(status=400)
    if not pending.filter(pk=photo_id).update(
        status=status,
        reason=reason,
        reviewed_by=request.user,
        reviewed_at=timezone.now(),
    ):
        raise Http404
    return redirect("moderation")
