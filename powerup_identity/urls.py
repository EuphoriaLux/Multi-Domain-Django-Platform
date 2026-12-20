from allauth.account import views as account
from django.urls import path, re_path
from django.views.generic import TemplateView

from . import social, views
from .views import portal


def screen(view, title):
    return portal(
        view.as_view(
            template_name="powerup_identity/auth.html", extra_context={"title": title}
        )
    )


urlpatterns = [
    path("", portal(views.dashboard)),
    path(
        "privacy/",
        portal(TemplateView.as_view(template_name="powerup_identity/privacy.html")),
        name="privacy",
    ),
    path("account/", portal(views.dashboard), name="dashboard"),
    path("account/name/", portal(views.update), {"action": "name"}, name="edit_name"),
    path(
        "account/email/<int:pk>/",
        portal(views.update),
        {"action": "primary"},
        name="primary",
    ),
    path(
        "account/disconnect/<int:pk>/",
        portal(views.update),
        {"action": "disconnect"},
        name="disconnect",
    ),
    path(
        "account/password/",
        portal(views.update),
        {"action": "password"},
        name="change_password",
    ),
    path("accounts/login/", portal(views.sign_in), name="account_login"),
    path("accounts/logout/", portal(views.sign_out), name="account_logout"),
    path(
        "accounts/password/reset/",
        screen(views.Recovery, "Set or reset password"),
        name="account_reset_password",
    ),
    path(
        "accounts/password/reset/done/",
        screen(account.PasswordResetDoneView, "Check your inbox"),
        name="account_reset_password_done",
    ),
    path(
        "accounts/password/reset/key/done/",
        screen(account.PasswordResetFromKeyDoneView, "Password updated"),
        name="account_reset_password_from_key_done",
    ),
    re_path(
        r"^accounts/password/reset/key/(?P<uidb36>[0-9A-Za-z]+)-(?P<key>.+)/$",
        screen(views.Reset, "Choose your password"),
        name="account_reset_password_from_key",
    ),
]

for key in social.PROVIDERS:
    prefix = f"accounts/{key}/login/"
    urlpatterns.append(
        path(prefix, portal(social.start), {"key": key}, name=f"{key}_login")
    )
    if key == "apple":
        urlpatterns.append(
            path(prefix + "callback/", portal(social.apple_post), name="apple_callback")
        )
        urlpatterns.append(
            path(
                prefix + "callback/finish/",
                portal(social.callback),
                {"key": key},
                name="apple_finish_callback",
            )
        )
    else:
        urlpatterns.append(
            path(
                prefix + "callback/",
                portal(social.callback),
                {"key": key},
                name=f"{key}_callback",
            )
        )
