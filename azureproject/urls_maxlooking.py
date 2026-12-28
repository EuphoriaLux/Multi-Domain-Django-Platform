"""Only mount the supported allauth flows. Other sites' social callbacks stay private."""

from allauth.account import views as account
from django.urls import include, path, re_path
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from maxlooking import discovery, social, views
from maxlooking.models import POLICY_VERSION

from . import facebook_deletion
from .urls_shared import csp_report, health_check


class ProviderOptions:
    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        data["providers"] = social.configured(self.request)
        return data


class LoginView(ProviderOptions, account.LoginView):
    pass


class SignupView(ProviderOptions, account.SignupView):
    pass


def auth(view, title):
    account_view = view.as_view(
        template_name="maxlooking/account.html", extra_context={"title": title}
    )
    return never_cache(account_view)


urlpatterns = [
    path("robots.txt", discovery.robots, name="robots_txt"),
    path("sitemap.xml", discovery.sitemap, name="sitemap"),
    path("social-preview.png", discovery.social_preview, name="social_preview"),
    path("facebook/data-deletion/", facebook_deletion.callback),
    path("data-deletion/status/", facebook_deletion.status),
    path("accounts/", include(social.urlpatterns)),
    path("photos/", views.gallery, name="gallery"),
    path("photos/<uuid:photo_id>/", views.image, name="image"),
    path("photos/<uuid:photo_id>/delete/", views.delete_photo, name="delete_photo"),
    path("moderation/", views.moderation, name="moderation"),
    path("moderation/<uuid:photo_id>/", views.decide, name="decide"),
    path("healthz/", health_check, name="health_check"),
    path("csp-report/", csp_report, name="csp_report"),
    path("", views.home, name="home"),
    path("compare/", views.compare, name="compare"),
    path(
        "privacy/",
        TemplateView.as_view(
            template_name="maxlooking/privacy.html",
            extra_context={"version": POLICY_VERSION},
        ),
        name="privacy",
    ),
    path(
        "demo/", TemplateView.as_view(template_name="maxlooking/demo.html"), name="demo"
    ),
    path("profile/", views.profile, name="profile"),
    path("consent/", views.consent, name="consent"),
    path("withdraw/", views.withdraw, name="withdraw"),
    path("accounts/login/", auth(LoginView, "Sign in"), name="account_login"),
    path(
        "accounts/signup/",
        auth(SignupView, "Create account"),
        name="account_signup",
    ),
    path(
        "accounts/logout/", auth(account.LogoutView, "Sign out"), name="account_logout"
    ),
    path(
        "accounts/inactive/",
        auth(account.AccountInactiveView, "Account inactive"),
        name="account_inactive",
    ),
    path(
        "accounts/confirm-email/",
        auth(account.EmailVerificationSentView, "Check your inbox"),
        name="account_email_verification_sent",
    ),
    path(
        "accounts/confirm-email/<str:key>/",
        auth(account.ConfirmEmailView, "Confirm email"),
        name="account_confirm_email",
    ),
    path(
        "accounts/password/reset/",
        auth(account.PasswordResetView, "Reset password"),
        name="account_reset_password",
    ),
    path(
        "accounts/password/reset/done/",
        auth(account.PasswordResetDoneView, "Check your inbox"),
        name="account_reset_password_done",
    ),
    path(
        "accounts/password/reset/key/done/",
        auth(account.PasswordResetFromKeyDoneView, "Password updated"),
        name="account_reset_password_from_key_done",
    ),
    re_path(
        r"^accounts/password/reset/key/(?P<uidb36>[0-9A-Za-z]+)-(?P<key>.+)/$",
        auth(account.PasswordResetFromKeyView, "Choose a new password"),
        name="account_reset_password_from_key",
    ),
]
