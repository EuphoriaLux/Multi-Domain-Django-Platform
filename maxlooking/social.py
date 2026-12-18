"""Site-scoped allauth sign-in. Never infer app assignments from another site."""

from functools import wraps

from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.internal.flows.signup import clear_pending_signup
from allauth.socialaccount.providers.apple import views as apple
from allauth.socialaccount.providers.base import AuthProcess
from allauth.socialaccount.providers.facebook import views as facebook
from allauth.socialaccount.providers.google import views as google
from allauth.socialaccount.providers.microsoft import views as microsoft
from django.contrib import messages
from django.contrib.sites.shortcuts import get_current_site
from django.shortcuts import redirect
from django.urls import path, reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from azureproject.domains import get_canonical_domain

PROVIDERS = {
    "google": ("Google", google.oauth2_callback),
    "facebook": ("Facebook", facebook.oauth2_callback),
    "microsoft": ("Microsoft", microsoft.oauth2_callback),
    "apple": ("Apple", apple.oauth2_callback),
}


def usable(app, provider):
    # A globally configured settings app is not a site assignment.
    if not app.pk or app.provider != provider or app.provider_id not in ("", provider):
        return False
    if not app.client_id or not app.secret or app.settings.get("hidden"):
        return False
    return provider != "apple" or bool(app.key and app.settings.get("certificate_key"))


def configured(request):
    """Match allauth's site lookup, excluding ambiguous, hidden or incomplete apps."""
    site = getattr(request, "site", None)
    if not site or get_canonical_domain(site.domain) != "maxlooking.lu":
        return {}
    if get_current_site(request).pk != site.pk:
        return {}
    apps = get_adapter(request).list_apps(request)
    result = {}
    for provider, (label, _) in PROVIDERS.items():
        matches = [
            app
            for app in apps
            if provider in (app.provider, app.provider_id)
            and not app.settings.get("hidden")
        ]
        if len(matches) == 1 and usable(matches[0], provider):
            result[provider] = label
    return result


def retry(request, *, cancelled=False):
    messages.info(
        request,
        (
            "Sign-in cancelled. Try again when you’re ready."
            if cancelled
            else "We couldn’t complete that sign-in. Try again or use your email and password."
        ),
    )
    return redirect("account_login")


@require_safe
def incomplete_signup(request):
    # No manual social signup form here. Never treat a typed email as verified.
    clear_pending_signup(request)
    return retry(request)


@never_cache
@require_POST
def start(request, provider):
    if request.user.is_authenticated:
        return redirect("profile")
    if provider not in configured(request):
        return retry(request)
    # Pin process, scope and destination. Do not accept connect, arbitrary
    # auth_params or next from the browser.
    return (
        get_adapter(request)
        .get_provider(request, provider)
        .redirect(request, process=AuthProcess.LOGIN, next_url=reverse("profile"))
    )


def guarded_callback(provider, callback):
    # Preserve allauth's CSRF exemption on Apple's cross-site form_post only.
    @never_cache
    @wraps(callback)
    def finish(request):
        if request.user.is_authenticated:
            return redirect("profile")
        if provider not in configured(request):
            return retry(request)
        return callback(request)

    return finish


urlpatterns = [
    path("3rdparty/signup/", incomplete_signup, name="socialaccount_signup"),
    path(
        "apple/login/callback/finish/",
        guarded_callback("apple", apple.oauth2_finish_login),
        name="apple_finish_callback",
    ),
]
for provider, (_, callback) in PROVIDERS.items():
    urlpatterns += [
        path(
            f"{provider}/login/",
            start,
            {"provider": provider},
            name=f"{provider}_login",
        ),
        path(
            f"{provider}/login/callback/",
            guarded_callback(provider, callback),
            name=f"{provider}_callback",
        ),
    ]
