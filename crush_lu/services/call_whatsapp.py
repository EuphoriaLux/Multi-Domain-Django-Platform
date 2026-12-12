"""Verification invitations and member choices from the signed WhatsApp webhook.

The only initiation point is a successful coach offer. A reply is bound to the
latest outbound message, the current invitation revision and both phone numbers.
Network calls happen after the transaction reserving the next prompt commits.
"""

import json
from datetime import timedelta
from functools import cache, partial
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone, translation
from django.utils.translation import gettext as _, pgettext

from crush_lu.models import CallAttempt, CrushCoach, VerificationCallInvite
from crush_lu.services import coach_whatsapp as wa
from crush_lu.services.call_invites import (
    apply_member_choice,
    available_choices,
    callable_profiles,
    lock_review,
)
from hub import whatsapp_service as transport
from hub.models import ErasedPhoneNumber, WhatsAppMessage

LANGUAGES = {"en": "English", "fr": "Français", "de": "Deutsch"}
LUX = ZoneInfo("Europe/Luxembourg")


@cache
def _templates():
    path = (
        Path(__file__).resolve().parents[1]
        / "whatsapp_templates"
        / "crush_coach_welcome.json"
    )
    return {
        entry["language"]: entry["components"]
        for entry in json.loads(path.read_text(encoding="utf-8"))
    }


def _names(coach, profile):
    return [" ".join(u.first_name.split()) for u in (profile.user, coach.user)]


def _variant(lang, names, direct):
    body, buttons = _templates()[lang]
    if direct:
        with translation.override(lang):
            text = _(
                "Hello %(member)s, I’m %(coach)s, your Crush.lu coach. Choose a time for your 15-minute verification call (Luxembourg time)."
            ) % {"member": names[0], "coach": names[1]}
            labels = [_("Selected times appear here")]
    else:
        text = body["text"].replace("{{1}}", names[0]).replace("{{2}}", names[1])
        labels = [button["text"] for button in buttons["buttons"]]
    return {"code": lang, "label": LANGUAGES[lang], "body": text, "buttons": labels}


def _status(coach, profile, *, initiating):
    number = coach.whatsapp_phone_number_id
    if not number or number == settings.META_PHONE_NUMBER_ID or not number.isdigit():
        return wa.FollowupStatus(False, _("You don't have a Crush WhatsApp number."))
    if initiating and not all(_names(coach, profile)):
        return wa.FollowupStatus(
            False, _("Both first names are needed for a WhatsApp invitation.")
        )
    return wa._outreach_status(
        coach, profile, wa.WELCOME_TEMPLATE, check_cooldown=initiating
    )


def invite_options(coach, profile):
    if not wa.welcome_enabled():
        return {"enabled": False}
    status = _status(coach, profile, initiating=True)
    language = (
        profile.preferred_language if profile.preferred_language in LANGUAGES else "en"
    )
    direct = settings.WHATSAPP_COACH_DIRECT_SEND
    return {
        "enabled": True,
        "ready": status.ready,
        "reason": status.reason,
        "language": language,
        "direct": direct,
        "variants": (
            [_variant(lang, _names(coach, profile), direct) for lang in LANGUAGES]
            if status.ready
            else []
        ),
    }


def welcome_receipt(invite):
    if not invite or not invite.whatsapp_message_id:
        return ""
    message = invite.whatsapp_message
    if message.status == WhatsAppMessage.Status.FAILED:
        return _(
            "WhatsApp could not confirm the welcome message. You can still suggest times on Crush.lu."
        )
    status = {
        WhatsAppMessage.Status.SENT: pgettext("whatsapp status", "Sent"),
        WhatsAppMessage.Status.DELIVERED: pgettext("whatsapp status", "Delivered"),
        WhatsAppMessage.Status.READ: pgettext("whatsapp status", "Read"),
    }.get(message.status, _("Pending"))
    return " · ".join(
        [_("Coach welcome on WhatsApp"), LANGUAGES.get(message.language, ""), status]
    )


def schedule_invitation(invite, language):
    if not wa.welcome_enabled():
        return
    profile = invite.submission.profile
    language = language or profile.preferred_language or "en"
    if language not in LANGUAGES:
        raise ValidationError(_("Choose English, French or German."))
    transaction.on_commit(
        partial(
            _send_offer,
            invite.revision,
            language,
            profile.phone_number,
            invite.coach.whatsapp_phone_number_id,
        ),
        robust=True,
    )


def _locked(revision, *, initiating):
    # The initial lookup only locates the calendar. Recheck under the same
    # locks as a signed-in booking, including the latest submission and owner.
    ref = (
        VerificationCallInvite.objects.filter(revision=revision, status="offered")
        .values("coach_id", "submission__profile_id")
        .first()
    )
    if not ref:
        return None
    try:
        submission = lock_review(ref["coach_id"], ref["submission__profile_id"])
    except ValidationError:
        return None
    coach = (
        CrushCoach.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(pk=submission.coach_id, is_active=True, user__is_active=True)
        .first()
    )
    profile = submission.profile
    if not coach or not _status(coach, profile, initiating=initiating).ready:
        return None
    if ErasedPhoneNumber.is_erased(profile.phone_number):
        return None
    invite = (
        VerificationCallInvite.objects.select_for_update()
        .filter(submission=submission, coach=coach, revision=revision, status="offered")
        .first()
    )
    if invite:
        invite.submission = submission
        invite.coach = coach
    return invite


def _label(start):
    return start.astimezone(LUX).strftime("%d/%m · %H:%M")


def _times(choices):
    buttons = [(f"pick{i}", _label(start)) for i, start in choices]
    if len(buttons) < 3:
        buttons.append(("other", _("Another time")))
    return buttons


def _queue(invite, language, text, buttons, *, initial=False, ttl=None):
    """Only reply IDs sent with this prompt are accepted. IDs contain no PII."""
    coach, profile = invite.coach, invite.submission.profile
    params = (
        {"1": _names(coach, profile)[0], "2": _names(coach, profile)[1]}
        if not text
        else {"actions": [key for key, _label_text in buttons]}
    )
    message = WhatsAppMessage.objects.create(
        user=coach.user,
        recipient="+" + wa._digits(profile.phone_number),
        business_phone_number_id=coach.whatsapp_phone_number_id,
        template_name=wa.WELCOME_TEMPLATE if initial else "",
        language=language,
        parameters=params,
        text=text,
        status_history=[{"status": "queued", "timestamp": transport.now_iso()}],
    )
    invite.whatsapp_prompt = message
    if initial:
        invite.whatsapp_message = message
    invite.save(update_fields=["whatsapp_prompt", "whatsapp_message"])
    actions = [(f"call:{invite.revision.hex}:{key}", label) for key, label in buttons]
    transaction.on_commit(
        partial(_deliver, message, actions, ttl, invite.pk, invite.revision, initial),
        robust=True,
    )


def _deliver(message, buttons, ttl, pk, revision, initial):
    # A coach can withdraw an invitation while the delivery waits for commit.
    invite = (
        VerificationCallInvite.objects.select_related(
            "coach__user", "submission__profile__user"
        )
        .filter(
            pk=pk,
            revision=revision,
            whatsapp_prompt=message,
            status="offered",
            coach__is_active=True,
            coach__user__is_active=True,
        )
        .first()
    )
    if not invite or not _reachable(invite, message):
        WhatsAppMessage.objects.filter(pk=message.pk, status="queued").update(
            status="failed"
        )
        return
    if message.text:
        result = transport.deliver_whatsapp_buttons(
            message, buttons=buttons, ttl_seconds=ttl
        )
    else:
        result = transport.deliver_whatsapp_template(
            message, quick_replies=[key for key, label in buttons]
        )
    if initial and result.status in ("sent", "delivered", "read"):
        CallAttempt.objects.create(
            submission=invite.submission,
            coach=invite.coach,
            logged_by=invite.coach.user,
            result="whatsapp_sent",
            notes=_("Coach welcome on WhatsApp"),
        )


def _reachable(invite, message):
    coach, profile = invite.coach, invite.submission.profile
    return (
        wa.welcome_enabled()
        and invite.submission.is_self_booking_open()
        and invite.submission.coach_id == coach.pk
        and message.user_id == coach.user_id
        and message.business_phone_number_id == coach.whatsapp_phone_number_id
        and message.recipient == "+" + wa._digits(profile.phone_number)
        and _status(coach, profile, initiating=False).ready
        and not ErasedPhoneNumber.is_erased(message.recipient)
        and callable_profiles().filter(pk=profile.pk).exists()
    )


@transaction.atomic
def _send_offer(revision, language, phone, number_id):
    if not wa.welcome_enabled():
        return
    invite = _locked(revision, initiating=True)
    if (
        not invite
        or invite.whatsapp_message_id
        or invite.coach.whatsapp_phone_number_id != number_id
    ):
        return
    if invite.submission.profile.phone_number != phone:
        return
    choices = available_choices(invite)
    if not choices:
        return
    with translation.override(language):
        if settings.WHATSAPP_COACH_DIRECT_SEND:
            ttl = min(43200, int((choices[0][1] - timezone.now()).total_seconds()))
            if ttl < 30:
                return
            body = _variant(
                language, _names(invite.coach, invite.submission.profile), True
            )["body"]
            _queue(invite, language, body, _times(choices), initial=True, ttl=ttl)
        else:
            _queue(invite, language, "", [("times", ""), ("coach", "")], initial=True)


def _reply_data(row):
    # Direct Send and template replies use button.payload. An in-window
    # interactive message returns interactive.button_reply.id instead.
    # The inbox falls back to ingestion time when a timestamp is missing.
    # Such a message cannot establish a valid WhatsApp reply window.
    timestamp = str(row.payload.get("timestamp", ""))
    if not timestamp.isascii() or not timestamp.isdigit():
        return None
    if row.message_type == "button":
        button = row.payload.get("button")
        key = button.get("payload") if isinstance(button, dict) else None
    else:
        interactive = row.payload.get("interactive")
        button = (
            interactive.get("button_reply") if isinstance(interactive, dict) else None
        )
        key = button.get("id") if isinstance(button, dict) else None
    context = row.payload.get("context")
    if (
        not isinstance(context, dict)
        or not isinstance(context.get("id"), str)
        or not context["id"]
        or not isinstance(key, str)
        or not key.startswith("call:")
    ):
        return None
    try:
        _, revision, action = key.split(":")
        return UUID(hex=revision), action, context["id"]
    except ValueError:
        return None


def handle_reply(row):
    if not wa.welcome_enabled() or not row.business_phone_number_id:
        return
    reply = _reply_data(row)
    if not reply:
        return
    revision, action, parent = reply
    if action == "coach":
        # The regular inbox alert has already been sent to the coach.
        return
    with transaction.atomic():
        invite = _locked(revision, initiating=False)
        if not invite or not invite.whatsapp_prompt_id:
            return
        prompt = invite.whatsapp_prompt
        allowed = (
            prompt.parameters.get("actions", []) if prompt.text else ["times", "coach"]
        )
        if (
            action not in allowed
            or prompt.wa_message_id != parent
            or prompt.status not in ("sent", "delivered", "read")
            or prompt.business_phone_number_id != row.business_phone_number_id
            or prompt.recipient != "+" + row.from_number
            or not _reachable(invite, prompt)
            or prompt.language not in LANGUAGES
            or not timezone.now() - wa.REPLY_WINDOW
            < row.received_at
            <= timezone.now() + timedelta(minutes=1)
        ):
            return
        with translation.override(prompt.language):
            _advance(invite, prompt, action)


def _advance(invite, prompt, action):
    choices = available_choices(invite)
    if action == "other" or not choices:
        apply_member_choice(invite, "request")
        text = _("Your coach will suggest new times.")
    elif action.startswith("book"):
        try:
            with transaction.atomic():
                apply_member_choice(invite, "book", action[4:])
        except (ValidationError, IntegrityError):
            # A different booking may have won the slot since the previous tap.
            invite.refresh_from_db()
            _show_times(invite, prompt.language, changed=True)
            return
        text = _(
            "Your verification call is confirmed for %(time)s (Luxembourg time)."
        ) % {"time": _label(invite.slot.start_at)}
    elif (
        action.startswith("pick")
        and action[4:].isdigit()
        and int(action[4:]) in dict(choices)
    ):
        index = int(action[4:])
        text = _("Confirm your 15-minute call at %(time)s (Luxembourg time)?") % {
            "time": _label(dict(choices)[index])
        }
        _queue(
            invite,
            prompt.language,
            text,
            [
                (f"book{index}", _("Confirm")),
                ("times", _("Change time")),
                ("other", _("Another time")),
            ],
        )
        return
    else:
        _show_times(invite, prompt.language, changed=action != "times")
        return
    transaction.on_commit(
        partial(_confirm, invite.pk, invite.revision, prompt, text), robust=True
    )


def _show_times(invite, language, *, changed):
    text = _("Choose a time for your 15-minute call (Luxembourg time).")
    if changed:
        text = (
            _("This time is no longer available. Please choose another.") + " " + text
        )
    _queue(invite, language, text, _times(available_choices(invite)))


def _confirm(pk, revision, prompt, text):
    invite = (
        VerificationCallInvite.objects.select_related(
            "coach__user", "submission__profile__user"
        )
        .filter(
            pk=pk, revision=revision, coach__is_active=True, coach__user__is_active=True
        )
        .first()
    )
    if invite and _reachable(invite, prompt):
        transport.send_whatsapp_text(
            sender=invite.coach.user,
            recipient=prompt.recipient,
            phone_number_id=prompt.business_phone_number_id,
            text=text,
        )
