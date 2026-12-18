from django import forms
from django.db import transaction
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from .decorators import ratelimit
from .services.event_alerts import EXPIRY, available, request_alerts, subscriptions


def _page(request, message, button=None, status=200):
    response = render(
        request,
        "crush_lu/event_alert.html",
        {"notice": message, "button": button},
        status=status,
    )
    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


@never_cache
@require_POST
@sensitive_post_parameters()
@ratelimit(key="ip", rate="6/h", method="POST")
def subscribe(request):
    try:
        email = forms.EmailField(max_length=254).clean(request.POST.get("email"))
    except forms.ValidationError:
        return _page(request, _("Enter a valid email address."), status=400)
    if request.POST.get("consent") != "yes":
        return _page(request, _("Please opt in to receive event alerts."), status=400)
    if not request.POST.get("website"):
        request_alerts(email, request.LANGUAGE_CODE)
    return _page(
        request,
        _(
            "If you are not already subscribed, check your inbox for a confirmation link. It expires in 48 hours."
        ),
    )


@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def action(request, action, token):
    if action not in {"confirm", "stop"}:
        raise Http404
    sub = subscriptions().select_for_update().filter(token=token).first()
    if not sub or (not sub.confirmed_at and sub.requested_at < timezone.now() - EXPIRY):
        return _page(request, _("This link is no longer valid."), status=410)
    if action == "stop":
        if request.method == "GET":
            return _page(
                request, _("Stop receiving new event emails?"), _("Stop event alerts")
            )
        sub.delete()
        return _page(request, _("Event alerts have been stopped."))
    if not sub.confirmed_at:
        if request.method == "GET":
            return _page(
                request,
                _("Receive an email when a new event opens?"),
                _("Confirm event alerts"),
            )
        sub.seen.add(*available().values_list("pk", flat=True))
        sub.confirmed_at = timezone.now()
        sub.save(update_fields=["confirmed_at"])
    return _page(
        request, _("Event alerts are on. You can unsubscribe in any alert email.")
    )
