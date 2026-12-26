"""Member-only Power-Up ID. No product session or product roles confer access."""

import logging
import time
from functools import wraps

from allauth.account import views as account
from allauth.account.forms import LoginForm, ResetPasswordForm
from allauth.account.internal.flows.password_change import finalize_password_change
from allauth.account.models import EmailAddress
from allauth.core import ratelimit
from allauth.socialaccount.models import SocialAccount
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse
from django.middleware.csrf import rotate_token
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_safe

from crush_lu.models import CrushProfile

from .access import LIFETIME, VIEW_SESSION, eligible, verified, viewer
from .routing import portal_for_request
from .services import Platform, has_membership

SESSION = "powerup_id_entered"
METHODS = {
    "google": "Google",
    "facebook": "Facebook",
    "microsoft": "Microsoft",
    "apple": "Apple",
}
logger = logging.getLogger(__name__)


def portal(view):
    @never_cache
    @sensitive_post_parameters()
    @wraps(view)
    def guarded(request, *args, **kwargs):
        request.identity_portal = portal_for_request(request)
        if not request.identity_portal:
            raise Http404
        response = view(request, *args, **kwargs)
        # no-referrer makes browsers send Origin: null on same-site form POSTs.
        # Keep external navigations private while preserving Django's CSRF checks.
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["X-Frame-Options"] = "DENY"
        return response

    return guarded


class MemberLoginForm(LoginForm):
    def clean(self):
        data = super().clean()
        if self.user and (
            not verified(self.user) or data["login"].lower() != self.user.email.lower()
        ):
            raise forms.ValidationError("Check your verified email and password.")
        return data


def mark_entry(request, user):
    if request.user.is_authenticated and request.user.pk == user.pk:
        request.session[SESSION] = [user.pk, time.time()]
        request.session.set_expiry(LIFETIME)
    elif VIEW_SESSION in request.session:
        # LoginForm sets its remember-me expiry after the adapter returns.
        request.session.set_expiry(LIFETIME)


class SignIn(account.LoginView):
    template_name = "powerup_identity/login.html"
    form_class = MemberLoginForm

    def get_context_data(self, **kwargs):
        from .social import buttons

        return super().get_context_data(**kwargs, providers=buttons(self.request))

    def get_success_url(self):
        return "/account/"

    def form_valid(self, form):
        if form.cleaned_data.get("password"):
            self.request.identity_login_owner = form.user.pk
        response = super().form_valid(form)
        mark_entry(self.request, form.user)
        return response


def fresh(request):
    owner, entered = request.session.get(SESSION, (None, 0))
    return (
        owner == request.user.pk
        and 0 <= time.time() - entered < LIFETIME
        and eligible(request.user)
    )


@require_safe
def dashboard(request):
    user = viewer(request)
    read_only = user is not None
    if not read_only and not fresh(request):
        return redirect("account_login")
    if not read_only:
        user = request.user
    crush = has_membership(user, Platform.CRUSH)
    looking = request.identity_portal.maxlooking_enabled and has_membership(
        user, Platform.MAXLOOKING
    )
    connections = [
        (
            pk,
            METHODS.get(provider, "LuxID" if provider == "luxid" else "Other provider"),
            not read_only and provider in METHODS,
        )
        for pk, provider in SocialAccount.objects.filter(user=user)
        .order_by("provider", "pk")
        .values_list("pk", "provider")
    ]
    return render(
        request,
        "powerup_identity/dashboard.html",
        {
            "account_page": True,
            "read_only": read_only,
            "member": {
                "first_name": user.first_name,
                "last_name": user.last_name,
                "full_name": user.get_full_name(),
                "email": user.email,
            },
            "crush_url": f"https://{request.identity_portal.crush}/en/id/data/",
            "looking_url": f"https://{request.identity_portal.maxlooking}/profile/#membership",
            "crush": crush,
            "looking": looking,
            "connections": connections,
            "addresses": (
                ()
                if read_only
                else EmailAddress.objects.filter(
                    user=user, verified=True, primary=False
                )
            ),
            "editable": not read_only and editable(user),
        },
    )


def editable(user):
    # A dating profile or verified legal identity has its own editing rules.
    return (
        not CrushProfile.objects.filter(user=user).exists()
        and not SocialAccount.objects.filter(
            user=user, provider__in=["luxid", "openid_connect"]
        ).exists()
    )


class NameForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ("first_name", "last_name")


@require_POST
def update(request, action, pk=None):
    if not fresh(request):
        return redirect("account_login")
    if not ratelimit.consume(request, action="reauthenticate", user=request.user):
        return HttpResponse("Too many attempts. Please wait a minute.", status=429)
    with transaction.atomic():
        user = get_object_or_404(
            get_user_model().objects.select_for_update(), pk=request.user.pk
        )
        if not eligible(user) or not user.check_password(
            request.POST.get("old_password", "")
        ):
            messages.error(request, "Check your current password and try again.")
            return redirect("dashboard")
        if action == "password":
            form = PasswordChangeForm(user, request.POST)
            if not form.is_valid():
                for error in form.errors.values():
                    messages.error(request, " ".join(error))
                return redirect("dashboard")
            form.save()
            finalize_password_change(request, user)
        elif action == "name" and editable(user):
            form = NameForm(request.POST, instance=user)
            if not form.is_valid():
                messages.error(request, "Check the name fields.")
                return redirect("dashboard")
            user.save(update_fields=["first_name", "last_name"])
            messages.success(request, "Your shared name has been saved.")
        elif action == "primary":
            address = get_object_or_404(
                EmailAddress.objects.select_for_update(),
                pk=pk,
                user=user,
                verified=True,
                primary=False,
            )
            address.user = user
            address.set_as_primary()
            messages.success(request, "Your primary email has changed.")
        elif action == "disconnect":
            connection = get_object_or_404(
                SocialAccount.objects.select_for_update(),
                pk=pk,
                user=user,
                provider__in=METHODS,
            )
            # Password proof plus a verified primary leaves a usable way back.
            try:
                with transaction.atomic():
                    connection.delete()
            except Exception:  # noqa: BLE001 - provider storage failure must roll back
                logger.error("Power-Up ID provider cleanup failed")
                messages.error(request, "Could not disconnect. Please try again later.")
                return redirect("dashboard")
            messages.success(
                request, "Sign-in method disconnected from your shared account."
            )
        else:
            raise PermissionDenied
    return redirect("dashboard")


@require_POST
def sign_out(request):
    if VIEW_SESSION in request.session and not request.user.is_authenticated:
        request.session.flush()
        rotate_token(request)
    else:
        logout(request)
    return redirect("account_login")


def sign_in(request):
    if viewer(request):
        return redirect("dashboard")
    if request.user.is_authenticated:
        if fresh(request):
            return redirect("dashboard")
        logout(request)
    return SignIn.as_view()(request)


class RecoveryForm(ResetPasswordForm):
    def save(self, request, **kwargs):
        self.users = [
            user
            for user in self.users
            if eligible(user)
            and user.email.lower() == self.cleaned_data["email"].lower()
        ]
        if self.users:
            return super().save(request, **kwargs)


class Recovery(account.PasswordResetView):
    form_class = RecoveryForm


class Reset(account.PasswordResetFromKeyView):
    def form_valid(self, form):
        if not eligible(self.reset_user):
            raise Http404
        return super().form_valid(form)
