"""One confirmation per address, then at most one announcement per public event."""

import logging
import uuid
from datetime import timedelta
from time import monotonic

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from azureproject.email_utils import send_domain_email
from crush_lu.models import EventAlertSubscription, MeetupEvent, UserDataConsent

log = logging.getLogger(__name__)
EXPIRY = timedelta(days=2)


def environment():
    return getattr(settings, "DJANGO_ENV", "local")


def subscriptions():
    return EventAlertSubscription.objects.filter(environment=environment())


def available():
    now = timezone.now()
    return MeetupEvent.objects.filter(
        is_published=True,
        is_cancelled=False,
        is_private_invitation=False,
        date_time__gt=now,
        registration_deadline__gt=now,
    ).exclude(title_en__icontains="[DEBUG]")


def link(subscription, action):
    # The opaque token is independent of the address. Do not trust the Host header.
    domain = "crush.lu" if environment() == "production" else "test.crush.lu"
    return (
        "https://"
        + domain
        + reverse(
            "crush_lu:alert_action",
            urlconf="azureproject.urls_crush",
            args=[action, subscription.token],
        )
    )


def banned(address):
    return UserDataConsent.objects.filter(
        user__email__iexact=address, crushlu_banned=True
    ).exists()


def request_alerts(email, language):
    email = email.lower()
    if banned(email):
        return
    now = timezone.now()
    with transaction.atomic():
        sub, created = (
            subscriptions()
            .select_for_update()
            .get_or_create(
                email=email, environment=environment(), defaults={"language": language}
            )
        )
        if not created:
            if sub.confirmed_at or sub.requested_at > now - timedelta(hours=1):
                return
            sub.language = language
            sub.token = uuid.uuid4()
            sub.requested_at = now
            sub.save(update_fields=["language", "requested_at", "token"])
    try:
        send_domain_email(
            _("Confirm your Crush.lu event alerts"),
            _(
                "Confirm within 48 hours to receive emails about new events. If you did not request this, ignore this email."
            )
            + "\n\n"
            + link(sub, "confirm")
            + "\n\n"
            + _("Cancel request")
            + "\n"
            + link(sub, "stop"),
            [email],
            domain="crush.lu",
        )
    except Exception:
        log.error("Event alert confirmation delivery failed")


def dispatch_alerts(limit=5):
    """Bounded tick. Claim before remote I/O so an ambiguous send is never replayed."""
    if environment() != "production":
        return 0
    start = monotonic()
    now = timezone.now()
    EventAlertSubscription.objects.filter(
        confirmed_at__isnull=True, requested_at__lt=now - EXPIRY
    ).delete()
    active = subscriptions().filter(confirmed_at__isnull=False)
    if not active.exists():
        return 0
    claimed = 0
    sent = 0
    for event in available().with_registration_counts().order_by("date_time"):
        if event.is_full and not event.uses_curated_registration:
            continue
        pending = active.exclude(seen=event)
        for pk in list(pending.order_by("pk").values_list("pk", flat=True)[:limit]):
            if claimed >= limit or monotonic() - start > 8:
                return sent
            with transaction.atomic():
                sub = active.select_for_update().filter(pk=pk).first()
                if not sub or sub.seen.filter(pk=event.pk).exists():
                    continue
                sub.seen.add(event)
                claimed += 1
            if banned(sub.email):
                continue
            with translation.override(sub.language):
                current = available().filter(pk=event.pk).first()
                if not current or not active.filter(pk=pk).exists():
                    continue
                url = "https://crush.lu" + reverse(
                    "crush_lu:event_detail",
                    urlconf="azureproject.urls_crush",
                    args=[current.pk],
                )
                body = "\n\n".join(
                    [
                        _("A new event is open on Crush.lu."),
                        current.title,
                        timezone.localtime(current.date_time).strftime(
                            "%d.%m.%Y · %H:%M"
                        ),
                        url,
                        _("Stop event alerts") + "\n" + link(sub, "stop"),
                    ]
                )
                try:
                    sent += bool(
                        send_domain_email(
                            _("New event on Crush.lu"),
                            body,
                            [sub.email],
                            domain="crush.lu",
                            email_purpose="campaign",
                        )
                    )
                except Exception:
                    log.error("Event alert delivery failed for event %s", event.pk)
    return sent
