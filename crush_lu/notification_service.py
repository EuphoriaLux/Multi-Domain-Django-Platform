# crush_lu/notification_service.py
"""
Unified Notification Service for Crush.lu

Sends push and email as independent channels based on user preferences:
1. If user has active push subscriptions with preference enabled, send push
2. If user has email preference enabled, send email
Both channels are attempted independently — push success does not suppress email.
"""

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from django.http import HttpRequest

logger = logging.getLogger(__name__)


class NotificationType(Enum):
    """
    Notification types with unique identifiers.

    The preference_key property maps to the suffix in both PushSubscription (notify_*)
    and EmailPreference (email_*) fields for preference checking.

    IMPORTANT: Each enum member MUST have a unique value to avoid Python's enum aliasing
    behavior where members with the same value become aliases of the first member.
    """

    PROFILE_APPROVED = "profile_approved"
    PROFILE_REVISION = "profile_revision"
    PHOTO_REVISION = "photo_revision"
    PHOTO_REVIEW_RETRACTED = "photo_review_retracted"
    PHOTO_ORDER_CHANGED = "photo_order_changed"
    PROFILE_REJECTED = "profile_rejected"
    PROFILE_RECONTACT = "profile_recontact"
    NEW_MESSAGE = "new_message"
    NEW_CONNECTION = "new_connection"
    CONNECTION_ACCEPTED = "connection_accepted"
    MUTUAL_MATCH = "mutual_match"
    EVENT_REMINDER = "event_reminder"
    EVENT_REGISTRATION = "event_registration"
    EVENT_WAITLIST = "event_waitlist"
    EVENT_WAITLIST_PROMOTED = "event_waitlist_promoted"
    EVENT_CURATED_SELECTED = "event_curated_selected"
    # The selection closed and this application did not get a place.
    EVENT_CURATED_NOT_SELECTED = "event_curated_not_selected"
    # To the event's coaches: an automatic curated-group repair needs a person.
    CURATED_GROUP_COACH_ALERT = "curated_group_coach_alert"
    SPARK_COACH_ASSIGNMENT = "spark_coach_assignment"
    SPARK_RECIPIENT_ASSIGNED = "spark_recipient_assigned"
    SPARK_JOURNEY_READY = "spark_journey_ready"
    SPARK_COMPLETED = "spark_completed"
    # Value kept equal to the bell row type the pre-#994 code wrote, so
    # existing Notification rows and any filter on it keep matching.
    CONNECT_WEEK_REQUEST = "connect_week_request_received"
    # One reminder while a received request is still open, sent by the hourly
    # sweep (services.connect_cycle.send_due_request_reminders).
    CONNECT_WEEK_REQUEST_REMINDER = "connect_week_request_reminder"

    @property
    def preference_key(self) -> str:
        """
        Map notification type to the preference field suffix.
        Multiple notification types can share a preference key.
        """
        preference_mapping = {
            "profile_approved": "profile_updates",
            "profile_revision": "profile_updates",
            "photo_revision": "profile_updates",
            "photo_review_retracted": "profile_updates",
            "photo_order_changed": "profile_updates",
            "profile_rejected": "profile_updates",
            "profile_recontact": "profile_updates",
            "new_message": "new_messages",
            "new_connection": "new_connections",
            "connection_accepted": "new_connections",
            "mutual_match": "new_connections",
            "event_reminder": "event_reminders",
            "event_registration": "event_reminders",
            "event_waitlist": "event_reminders",
            "event_waitlist_promoted": "event_reminders",
            "event_curated_selected": "event_reminders",
            "event_curated_not_selected": "event_reminders",
            "curated_group_coach_alert": "event_reminders",
            "spark_coach_assignment": "event_reminders",
            "spark_recipient_assigned": "new_connections",
            "spark_journey_ready": "new_connections",
            "spark_completed": "new_connections",
            "connect_week_request_received": "new_connections",
            "connect_week_request_reminder": "new_connections",
        }
        return preference_mapping.get(self.value, self.value)

    @property
    def email_preference_key(self) -> str:
        """The can_send_email() type that gates the email channel.

        Same as preference_key, except for a waitlist promotion or a curated
        selection: each tells a member about a seat they now hold, so its
        email is transactional (TRANSACTIONAL_EMAIL_TYPES) and ignores the
        event-reminders toggle, while push still follows the device's switch.
        """
        if self in (
            NotificationType.EVENT_WAITLIST_PROMOTED,
            NotificationType.EVENT_CURATED_SELECTED,
        ):
            return "event_seat_granted"
        if self is NotificationType.EVENT_CURATED_NOT_SELECTED:
            # The outcome of the member's own application, not a reminder.
            return "event_application_outcome"
        if self is NotificationType.CURATED_GROUP_COACH_ALERT:
            # Staff work, not a member reminder: a coach who switched event
            # reminders off must still hear that a group needs a decision.
            return "coach_curated_group_alert"
        return self.preference_key


@dataclass
class NotificationResult:
    """
    Result of notification delivery attempt.
    Tracks what was attempted and what succeeded.
    """

    # Push notification results
    push_attempted: bool = False
    push_success_count: int = 0
    push_failed_count: int = 0

    # Email notification results
    email_attempted: bool = False
    email_sent: bool = False
    email_skipped_reason: Optional[str] = None  # 'user_unsubscribed', 'no_email'

    # In-app notification (bell) — always written when supported
    inapp_created: bool = False
    inapp_id: Optional[int] = None

    # True when a dedupe_key claim lost the race to a concurrent sender, so
    # this call delivered nothing on purpose. Distinct from "everything failed".
    deduped: bool = False

    # Errors for debugging
    errors: list = field(default_factory=list)

    @property
    def push_success(self) -> bool:
        """Returns True if at least one push notification succeeded."""
        return self.push_success_count > 0

    @property
    def any_delivered(self) -> bool:
        """Returns True if notification was delivered via any channel."""
        return self.push_success or self.email_sent or self.inapp_created


def curated_group_coach_alert_text(event, reason, count):
    """Title and body of the coach alert, in the active language.

    ``held``: an automatic repair kept every seat and left the group degraded.
    ``uninvited``: a repair rebuilt the group with ``count`` members who hold
    no seat yet, and only Invite seats and tells them.
    """
    from django.utils.translation import gettext as _
    from django.utils.translation import ngettext

    if reason == "uninvited":
        return (
            _("A group for {title} needs inviting").format(title=event.title),
            ngettext(
                "A cancellation rebuilt a group for {title}. {count} member in "
                "it has not been invited yet: run Invite so they are told.",
                "A cancellation rebuilt a group for {title}. {count} members in "
                "it have not been invited yet: run Invite so they are told.",
                count,
            ).format(title=event.title, count=count),
        )
    return (
        _("A group for {title} needs a decision").format(title=event.title),
        _(
            "A member left a group for {title} and it could not be rebuilt "
            "automatically. Everyone else keeps their place and can be checked "
            "in as usual. Open the event to decide what to do."
        ).format(title=event.title),
    )


class NotificationService:
    """
    Unified notification service with independent push and email channels based on user preferences.

    Usage:
        result = NotificationService.notify(
            user=user,
            notification_type=NotificationType.PROFILE_APPROVED,
            context={'profile': profile, 'coach_notes': notes},
            request=request
        )
    """

    @staticmethod
    def notify(
        user,
        notification_type: NotificationType,
        context: dict,
        request: Optional[HttpRequest] = None,
        dedupe_key: Optional[str] = None,
        inapp_first: bool = False,
        write_inapp: bool = True,
        deadline: Optional[float] = None,
        email_first: bool = False,
        on_email_sent: Optional[Callable[[], None]] = None,
        send_email: bool = True,
    ) -> NotificationResult:
        """
        Send notification via independent push and email channels.

        Both channels are attempted based on user preferences — push success
        does not suppress email delivery.

        Args:
            user: Django User object (recipient)
            notification_type: Type of notification to send
            context: Dict with notification-specific data (profile, message, event, etc.)
            request: Optional Django request for URL generation
            dedupe_key: Optional once-only claim token. When given, the in-app
                row is written BEFORE any external channel and a unique
                constraint decides who delivers; a caller that loses the race
                returns immediately having sent nothing. Callers that want a
                notification per call leave this None and keep the original
                ordering (external channels first, bell row last).
            inapp_first: Write the bell row before any external channel,
                without a claim. For a notice whose bell is the one guaranteed
                record: a push or email that hangs until the worker is killed
                can then no longer take the bell down with it.
            write_inapp: False when the caller already wrote the bell row
                itself, e.g. a batch that persists every member's row before
                any network delivery starts. Ignored with a dedupe_key.
            deadline: Optional ``time.monotonic()`` value. An external channel
                (web/iOS/Android push, email) that has not started by then is
                skipped and logged, so the whole delivery fits a request. The
                bell row is never subject to it.
            email_first: Send the email before the push channels, for a notice
                whose email is the primary channel and must not lose the
                deadline to slow push providers.
            on_email_sent: Called as soon as the email is sent, before any
                channel that follows it, so a caller can record the delivery
                durably even if a later push hangs until the worker is killed.
            send_email: False when the caller sends the email itself, e.g. a
                durable outbox that retries the email until it goes but must
                not repeat the bell or the push on each retry.

        Returns:
            NotificationResult with delivery status
        """
        result = NotificationResult()
        preference_key = notification_type.preference_key

        # --- Claim (only when the caller asked to be deduped) ---
        #
        # Ordering is the entire point. Checking "has this been sent?" and then
        # sending is two steps, and two approval paths (a bulk admin action and
        # a door scan) can both read "no" before either writes. Writing the row
        # first turns the question into one the database answers exactly once:
        # the loser gets IntegrityError and stops, having sent nothing.
        #
        # The claim is its own atomic block so a lost race cannot poison an
        # outer transaction — the caller (e.g. the door view) may well be
        # inside one, and a broken transaction there would roll back the
        # decision this notification is announcing.
        if dedupe_key is not None:
            from django.db import IntegrityError, transaction

            from .models import Notification

            payload = NotificationService._render_inapp_payload(
                user, notification_type, context, request
            )
            if payload:
                try:
                    with transaction.atomic():
                        obj = Notification.objects.create(
                            user=user,
                            notification_type=notification_type.value,
                            title=str(payload.get("title", ""))[:200],
                            body=str(payload.get("body", "")),
                            link_url=payload.get("link_url", ""),
                            metadata=payload.get("metadata", {}) or {},
                            dedupe_key=dedupe_key,
                        )
                    result.inapp_created = True
                    result.inapp_id = obj.id
                except IntegrityError:
                    result.deduped = True
                    logger.info(
                        "Skipping %s for %s: dedupe_key %r already claimed by a "
                        "concurrent sender",
                        notification_type.name,
                        user.username,
                        dedupe_key,
                    )
                    return result
        elif inapp_first and write_inapp:
            NotificationService._write_inapp_row(
                user, notification_type, context, request, result
            )

        def deadline_passed(channel: str) -> bool:
            """True once the caller's wall-clock deadline is spent (logged).

            Checked before each external channel starts; a channel already
            running is bounded by its own timeouts and fan-out budget.
            """
            if deadline is None or time.monotonic() < deadline:
                return False
            logger.warning(
                "Skipping %s for user %s (%s): notice deadline passed",
                channel,
                user.pk,
                notification_type.name,
            )
            result.errors.append(f"{channel} skipped: deadline")
            return True

        # --- Push channel (independent) ---
        def push_channels():
            try:
                from .ios_push import eligible_devices
                from .models import AndroidAppDevice, PushSubscription
                from .push_notifications import without_web_push_to

                push_filter = {f"notify_{preference_key}": True}
                push_subscriptions = PushSubscription.objects.filter(
                    user=user, enabled=True, **push_filter
                )
                ios_devices = eligible_devices(user.pk).filter(**push_filter)
                android_devices = AndroidAppDevice.objects.filter(
                    user=user,
                    enabled=True,
                    **push_filter,
                )
                if (
                    push_subscriptions.exists()
                    or ios_devices.exists()
                    or android_devices.exists()
                ):
                    result.push_attempted = True

                # The apps first: a member who has the Flutter app needs no
                # second copy from the browser on the same phone.
                served_by_app = False
                if ios_devices.exists() and not deadline_passed("iOS push"):
                    try:
                        ios_result = NotificationService._send_ios_push(
                            user, notification_type, context, request
                        )
                        result.push_success_count += ios_result.get("success", 0)
                        result.push_failed_count += ios_result.get("failed", 0)
                    except Exception as e:
                        logger.error(f"Error sending iOS push to {user.username}: {e}")
                        result.errors.append(f"iOS push error: {e}")
                        result.push_failed_count += 1

                if android_devices.exists() and not deadline_passed("Android push"):
                    try:
                        android_result = NotificationService._send_android_push(
                            user, notification_type, context, request
                        )
                        result.push_success_count += android_result.get("success", 0)
                        result.push_failed_count += android_result.get("failed", 0)
                        served_by_app = android_result.get("member_app_success", 0) > 0
                    except Exception as e:
                        logger.error(
                            f"Error sending Android push to {user.username}: {e}"
                        )
                        result.errors.append(f"Android push error: {e}")
                        result.push_failed_count += 1

                if push_subscriptions.exists() and not deadline_passed("web push"):
                    try:
                        with without_web_push_to("Android" if served_by_app else ""):
                            push_result = NotificationService._send_push(
                                user, notification_type, context
                            )
                        result.push_success_count += push_result.get("success", 0)
                        result.push_failed_count += push_result.get("failed", 0)
                    except Exception as e:
                        logger.error(f"Error sending push to {user.username}: {e}")
                        result.errors.append(f"Push error: {e}")
                        result.push_failed_count += 1
            except Exception as e:
                logger.error(f"Error checking push subscriptions: {e}")
                result.errors.append(f"Push check error: {e}")

        # --- Email channel (independent) ---
        def email_channel():
            try:
                from .email_helpers import can_send_email

                if deadline_passed("email"):
                    result.email_skipped_reason = "deadline"
                elif can_send_email(user, notification_type.email_preference_key):
                    result.email_attempted = True
                    email_sent = NotificationService._send_email(
                        user, notification_type, context, request
                    )
                    result.email_sent = email_sent
                    if email_sent:
                        logger.info(
                            "Email sent to user %s (%s)",
                            user.pk,
                            notification_type.name,
                        )
                        if on_email_sent is not None:
                            on_email_sent()
                else:
                    result.email_skipped_reason = "user_unsubscribed"
                    logger.info(
                        "Email skipped for user %s (%s): user unsubscribed",
                        user.pk,
                        notification_type.name,
                    )
            except Exception as e:
                logger.error("Error sending email to user %s: %s", user.pk, e)
                result.errors.append(f"Email error: {e}")

        channels = (
            (email_channel, push_channels)
            if email_first
            else (push_channels, email_channel)
        )
        for channel in channels:
            if channel is email_channel and not send_email:
                continue
            channel()

        # --- In-app channel (bell) — always create a row, independent of opt-outs.
        # The bell is a historical surface; users can ignore it. They cannot opt
        # out of having a record per privacy/audit reasons, but they are not
        # actively pushed anything when only this channel fires.
        #
        # Skipped when a dedupe_key was given: that row was already written
        # above as the claim, and writing it here too would both duplicate the
        # bell entry and trip the very constraint that guarded the send. Also
        # skipped when inapp_first already wrote it; retried if that failed.
        if write_inapp and not result.inapp_created:
            NotificationService._write_inapp_row(
                user, notification_type, context, request, result
            )

        return result

    @staticmethod
    def _write_inapp_row(
        user,
        notification_type: "NotificationType",
        context: dict,
        request: Optional[HttpRequest],
        result: NotificationResult,
    ) -> None:
        """Write the bell row and record it on ``result``; never raises."""
        try:
            from .models import Notification

            payload = NotificationService._render_inapp_payload(
                user, notification_type, context, request
            )
            if payload:
                obj = Notification.objects.create(
                    user=user,
                    notification_type=notification_type.value,
                    title=payload.get("title", "")[:200],
                    body=payload.get("body", ""),
                    link_url=payload.get("link_url", ""),
                    metadata=payload.get("metadata", {}) or {},
                )
                result.inapp_created = True
                result.inapp_id = obj.id
        except Exception as e:
            logger.error(
                "Error writing in-app notification for user %s: %s", user.pk, e
            )
            result.errors.append(f"In-app error: {e}")

    @staticmethod
    def _render_inapp_payload(
        user,
        notification_type: "NotificationType",
        context: dict,
        request: Optional[HttpRequest],
    ) -> Optional[dict]:
        """Build (title, body, link_url) for the in-app notification row.

        Falls back to a generic payload for types without dedicated rendering.
        Returns None to skip in-app creation entirely.
        """
        from django.utils.translation import gettext as _
        from django.utils import translation
        from .email_helpers import get_user_preferred_language

        lang = get_user_preferred_language(user=user, request=request, default="en")

        def get_user_language_url(user, url_name, request, kwargs=None):
            """Build a relative path for the bell deep-link.

            Uses a small URL→path map instead of reverse() because reverse()
            depends on whichever URL conf is currently active (which may not
            be the crush_lu one when this runs in a Celery task or mgmt
            command). Paths returned do NOT include the language prefix —
            LocaleMiddleware adds it on the click request based on the user's
            session locale.
            """
            url_paths = {
                "crush_lu:dashboard": "/dashboard/",
                "crush_lu:edit_profile": "/id/profile/",
                "crush_lu:edit_profile_photos": "/id/profile/?section=photos",
                "crush_lu:my_connections": "/my-connections/",
                "crush_lu:my_events": "/my-events/",
                "crush_lu:connect_week_inbox": "/crush-connect/week/inbox/",
            }
            if url_name in url_paths:
                return url_paths[url_name]
            if (
                url_name == "crush_lu:event_detail"
                and kwargs
                and kwargs.get("event_id")
            ):
                return f"/events/{kwargs['event_id']}/"
            if (
                url_name == "crush_lu:coach_event_detail"
                and kwargs
                and kwargs.get("event_id")
            ):
                return f"/coach/events/{kwargs['event_id']}/?status=groups"
            # Sane fallback so we always have *somewhere* to send the user
            return "/dashboard/"

        with translation.override(lang):
            event = context.get("event")

            if notification_type == NotificationType.PROFILE_APPROVED:
                dashboard_url = get_user_language_url(
                    user, "crush_lu:dashboard", request
                )
                return {
                    "title": _("You're verified — welcome to Crush.lu!"),
                    "body": _(
                        "Your profile is officially live! See how your profile looks and explore upcoming events."
                    ),
                    "link_url": f"{dashboard_url}?welcome=verified",
                }

            if notification_type == NotificationType.PROFILE_REVISION:
                feedback = context.get("feedback") or context.get("coach_notes", "")
                body_str = str(_("Your coach asked for a few changes."))
                if feedback:
                    body_str = f"{body_str} {feedback}"
                return {
                    "title": _("Profile revision requested"),
                    "body": body_str,
                    "link_url": get_user_language_url(
                        user, "crush_lu:edit_profile", request
                    ),
                }

            if notification_type == NotificationType.PHOTO_REVISION:
                # Photo moderation never touches profile approval: ask only
                # for the replacement photos, never a profile resubmission.
                # One member card is one notice, naming every photo.
                from crush_lu.photo_review_reasons import photo_revision_items

                items = photo_revision_items(_photo_revision_photos(context))
                if len(items) == 1:
                    body_str = str(
                        _(
                            "Your coach asked you to replace your %(photo)s. The rest of your profile can stay as it is."
                        )
                    ) % {"photo": items[0]["slot_label"]}
                    advice = context.get("feedback") or items[0]["advice"]
                    body_str = f"{body_str} {advice}"
                    title = _("Please replace your profile photo")
                else:
                    body_str = str(
                        _(
                            "Your coach asked you to replace these photos: %(photos)s. The rest of your profile can stay as it is."
                        )
                    ) % {
                        "photos": "; ".join(
                            f"{item['slot_label']} ({item['reason_label']})"
                            for item in items
                        )
                    }
                    title = _("Please replace %(count)s of your profile photos") % {
                        "count": len(items)
                    }
                return {
                    "title": title,
                    "body": body_str,
                    "link_url": get_user_language_url(
                        user, "crush_lu:edit_profile_photos", request
                    ),
                    "metadata": {"photo_review_log_id": context["photo_review_log_id"]},
                }

            if notification_type == NotificationType.PHOTO_REVIEW_RETRACTED:
                return {
                    "title": _("Photo revision request withdrawn"),
                    "body": _(
                        "Your coach withdrew the earlier photo revision request. You do not need to replace your photo because of that request."
                    ),
                    "link_url": get_user_language_url(
                        user, "crush_lu:edit_profile", request
                    ),
                    "metadata": {"photo_review_log_id": context["photo_review_log_id"]},
                }

            if notification_type == NotificationType.PHOTO_ORDER_CHANGED:
                # A coach changed someone else's profile: always say so
                # (services/photo_order.py).
                title, body = _photo_order_changed_text(context["main_changed"])
                return {
                    "title": title,
                    "body": body,
                    "link_url": get_user_language_url(
                        user, "crush_lu:edit_profile_photos", request
                    ),
                    "metadata": {"photo_swap_id": context["photo_swap_id"]},
                }

            if notification_type == NotificationType.PROFILE_REJECTED:
                return {
                    # str() inside the override: a caller may pass a lazy
                    # gettext proxy as the reason (the door rejection does, so
                    # the email renders it in the member's language), and the
                    # bell row is written by Notification.objects.create long
                    # after this override has exited — resolving it there would
                    # pick up whichever locale the acting coach was using.
                    "title": _("Profile not approved"),
                    "body": str(
                        context.get("feedback") or context.get("coach_notes", "") or ""
                    ),
                    "link_url": get_user_language_url(
                        user, "crush_lu:dashboard", request
                    ),
                }

            if notification_type == NotificationType.PROFILE_RECONTACT:
                return {
                    "title": _("Your coach would like to talk"),
                    "body": _("Open your dashboard to see how to reach them."),
                    "link_url": get_user_language_url(
                        user, "crush_lu:dashboard", request
                    ),
                }

            if notification_type == NotificationType.NEW_MESSAGE:
                msg = context.get("message")
                preview = ""
                if msg is not None:
                    preview = (getattr(msg, "message", "") or "")[:140]
                return {
                    "title": _("New message"),
                    "body": preview,
                    "link_url": get_user_language_url(
                        user, "crush_lu:my_connections", request
                    ),
                }

            if notification_type == NotificationType.NEW_CONNECTION:
                return {
                    "title": _("New connection request"),
                    "body": _("Someone you met wants to connect."),
                    "link_url": get_user_language_url(
                        user, "crush_lu:my_connections", request
                    ),
                }

            if notification_type == NotificationType.CONNECTION_ACCEPTED:
                return {
                    "title": _("Your connection request was accepted"),
                    "body": _("Open your connections to start chatting."),
                    "link_url": get_user_language_url(
                        user, "crush_lu:my_connections", request
                    ),
                }

            if notification_type == NotificationType.MUTUAL_MATCH:
                return {
                    "title": _("It's a mutual match"),
                    "body": _("You both said yes — say hi."),
                    "link_url": get_user_language_url(
                        user, "crush_lu:my_connections", request
                    ),
                }

            if notification_type == NotificationType.CONNECT_WEEK_REQUEST:
                weekly_request = context.get("weekly_request")
                return {
                    "title": _("Someone wants to get to know you"),
                    "body": _(
                        "A Crush Connect member chose you after a full week of Connect "
                        "encounters. Take a look and decide."
                    ),
                    "link_url": get_user_language_url(
                        user, "crush_lu:connect_week_inbox", request
                    ),
                    "metadata": {
                        "weekly_request_id": (
                            weekly_request.pk if weekly_request else None
                        )
                    },
                }

            if notification_type == NotificationType.CONNECT_WEEK_REQUEST_REMINDER:
                weekly_request = context.get("weekly_request")
                return {
                    "title": _("A request is waiting for your answer"),
                    "body": _(
                        "A Crush Connect member chose you and their request "
                        "closes soon. Take a look and decide."
                    ),
                    "link_url": get_user_language_url(
                        user, "crush_lu:connect_week_inbox", request
                    ),
                    "metadata": {
                        "weekly_request_id": (
                            weekly_request.pk if weekly_request else None
                        )
                    },
                }

            if notification_type == NotificationType.EVENT_REMINDER and event:
                return {
                    "title": _("Event reminder: {title}").format(title=event.title),
                    "body": _("Make sure you're ready — check the details."),
                    "link_url": get_user_language_url(
                        user,
                        "crush_lu:event_detail",
                        request,
                        kwargs={"event_id": event.id},
                    ),
                }

            if notification_type == NotificationType.EVENT_REGISTRATION and event:
                return {
                    "title": _("You're registered for {title}").format(
                        title=event.title
                    ),
                    "body": _("See you there!"),
                    "link_url": get_user_language_url(
                        user,
                        "crush_lu:event_detail",
                        request,
                        kwargs={"event_id": event.id},
                    ),
                }

            if notification_type == NotificationType.EVENT_WAITLIST and event:
                return {
                    "title": _("On the waitlist: {title}").format(title=event.title),
                    "body": _("We'll notify you if a spot opens up."),
                    "link_url": get_user_language_url(
                        user,
                        "crush_lu:event_detail",
                        request,
                        kwargs={"event_id": event.id},
                    ),
                }

            if notification_type == NotificationType.EVENT_WAITLIST_PROMOTED and event:
                # A paid event admits a promoted member as "pending": the seat
                # is held but not confirmed until they pay.
                registration = context.get("registration")
                if registration is not None and registration.status == "pending":
                    title = _("A spot opened up for {title}").format(title=event.title)
                    from crush_lu.services.event_payments import (
                        online_payments_paused,
                    )

                    if online_payments_paused():
                        body = _(
                            "You were on the waitlist and your spot is reserved. "
                            "Please pay in cash at the door."
                        )
                    else:
                        body = _(
                            "You were on the waitlist and your spot is reserved. "
                            "Complete payment to confirm it."
                        )
                else:
                    title = _("A spot opened up: you're in for {title}").format(
                        title=event.title
                    )
                    body = _(
                        "You were on the waitlist and your spot is now "
                        "confirmed. If you can't come any more, please cancel "
                        "so the next person gets it."
                    )
                return {
                    "title": title,
                    "body": body,
                    "link_url": get_user_language_url(
                        user,
                        "crush_lu:event_detail",
                        request,
                        kwargs={"event_id": event.id},
                    ),
                    "metadata": {
                        "registration_id": (
                            registration.pk if registration is not None else None
                        )
                    },
                }

            if notification_type == NotificationType.EVENT_CURATED_SELECTED and event:
                # Load-bearing, not cosmetic: the curated outbox claims this
                # bell row with a dedupe_key, and notify() only claims when a
                # payload exists. Same seat states as a waitlist promotion: a
                # paid event selects into "pending", a free one into
                # "confirmed".
                registration = context.get("registration")
                title = _("Good news: you have a place at {title}").format(
                    title=event.title
                )
                if registration is not None and registration.status == "pending":
                    from crush_lu.services.event_payments import (
                        online_payments_paused,
                    )

                    if online_payments_paused():
                        body = _(
                            "You were selected for one of the evening's groups "
                            "and your place is reserved. Please pay in cash at "
                            "the door."
                        )
                    else:
                        body = _(
                            "You were selected for one of the evening's groups "
                            "and your place is reserved. Complete payment to "
                            "confirm it."
                        )
                else:
                    body = _(
                        "You were selected for one of the evening's groups and "
                        "your place is confirmed. If you can't come any more, "
                        "please cancel so someone else can take it."
                    )
                return {
                    "title": title,
                    "body": body,
                    "link_url": get_user_language_url(
                        user,
                        "crush_lu:event_detail",
                        request,
                        kwargs={"event_id": event.id},
                    ),
                    "metadata": {
                        "registration_id": (
                            registration.pk if registration is not None else None
                        )
                    },
                }

            if (
                notification_type == NotificationType.EVENT_CURATED_NOT_SELECTED
                and event
            ):
                registration = context.get("registration")
                return {
                    "title": _("No place at {title} this time").format(
                        title=event.title
                    ),
                    "body": _(
                        "The groups for this evening are complete and we could "
                        "not offer you a place. Thank you for applying. We hope "
                        "to see you at one of our next evenings."
                    ),
                    "link_url": get_user_language_url(
                        user,
                        "crush_lu:event_detail",
                        request,
                        kwargs={"event_id": event.id},
                    ),
                    "metadata": {
                        "registration_id": (
                            registration.pk if registration is not None else None
                        )
                    },
                }

            if (
                notification_type == NotificationType.CURATED_GROUP_COACH_ALERT
                and event
            ):
                title, body = curated_group_coach_alert_text(
                    event, context.get("reason"), context.get("count", 0)
                )
                return {
                    "title": title,
                    "body": body,
                    "link_url": get_user_language_url(
                        user,
                        "crush_lu:coach_event_detail",
                        request,
                        kwargs={"event_id": event.id},
                    ),
                    "metadata": {
                        "reason": context.get("reason"),
                        "count": context.get("count", 0),
                    },
                }

            # Generic fallback — record the type even if we don't have a
            # bespoke render path. Better to surface "something happened" than
            # silently drop.
            return {
                "title": _("New update"),
                "body": "",
                "link_url": get_user_language_url(user, "crush_lu:dashboard", request),
            }

    @staticmethod
    def _send_push(user, notification_type: NotificationType, context: dict) -> dict:
        """
        Route to appropriate push notification function.

        Returns:
            dict: {'success': int, 'failed': int, 'total': int}
        """
        from . import push_notifications

        try:
            if notification_type == NotificationType.PROFILE_APPROVED:
                return push_notifications.send_profile_approved_notification(user) or {}

            elif notification_type == NotificationType.PROFILE_REVISION:
                feedback = context.get("feedback", context.get("coach_notes", ""))
                return (
                    push_notifications.send_profile_revision_notification(
                        user, feedback
                    )
                    or {}
                )

            elif notification_type in (
                NotificationType.PHOTO_REVISION,
                NotificationType.PHOTO_REVIEW_RETRACTED,
            ):
                payload = NotificationService._render_inapp_payload(
                    user, notification_type, context, None
                )
                return (
                    push_notifications.send_push_notification(
                        user=user,
                        title=payload["title"],
                        body=payload["body"],
                        url=payload["link_url"],
                        tag=f"photo-review-{context['photo_review_log_id']}",
                        preference_key="profile_updates",
                    )
                    or {}
                )

            elif notification_type == NotificationType.PHOTO_ORDER_CHANGED:
                payload = NotificationService._render_inapp_payload(
                    user, notification_type, context, None
                )
                return (
                    push_notifications.send_push_notification(
                        user=user,
                        title=payload["title"],
                        body=payload["body"],
                        url=payload["link_url"],
                        tag=f"photo-order-{context['photo_swap_id']}",
                        preference_key="profile_updates",
                    )
                    or {}
                )

            elif notification_type == NotificationType.PROFILE_REJECTED:
                reason = context.get("feedback", context.get("coach_notes", ""))
                return (
                    push_notifications.send_profile_rejected_notification(user, reason)
                    or {}
                )

            elif notification_type == NotificationType.PROFILE_RECONTACT:
                return (
                    push_notifications.send_profile_recontact_notification(user) or {}
                )

            elif notification_type == NotificationType.NEW_MESSAGE:
                message = context.get("message")
                if message:
                    return (
                        push_notifications.send_new_message_notification(user, message)
                        or {}
                    )

            elif notification_type in (
                NotificationType.NEW_CONNECTION,
                NotificationType.CONNECTION_ACCEPTED,
                NotificationType.MUTUAL_MATCH,
            ):
                connection = context.get("connection")
                if connection:
                    return (
                        push_notifications.send_new_connection_notification(
                            user, connection
                        )
                        or {}
                    )

            elif notification_type == NotificationType.EVENT_REMINDER:
                event = context.get("event")
                if event:
                    return push_notifications.send_event_reminder(user, event) or {}

            elif notification_type == NotificationType.EVENT_WAITLIST_PROMOTED:
                registration = context.get("registration")
                payload = NotificationService._render_inapp_payload(
                    user, notification_type, context, None
                )
                if registration and payload:
                    return (
                        push_notifications.send_push_notification(
                            user=user,
                            title=payload["title"],
                            body=payload["body"],
                            url=payload["link_url"],
                            tag=f"waitlist-promoted-{registration.pk}",
                            preference_key=notification_type.preference_key,
                        )
                        or {}
                    )

            elif notification_type == NotificationType.EVENT_CURATED_SELECTED:
                registration = context.get("registration")
                payload = NotificationService._render_inapp_payload(
                    user, notification_type, context, None
                )
                if registration and payload:
                    return (
                        push_notifications.send_push_notification(
                            user=user,
                            title=payload["title"],
                            body=payload["body"],
                            url=payload["link_url"],
                            tag=f"curated-selected-{registration.pk}",
                            preference_key=notification_type.preference_key,
                        )
                        or {}
                    )

            elif notification_type == NotificationType.EVENT_CURATED_NOT_SELECTED:
                registration = context.get("registration")
                payload = NotificationService._render_inapp_payload(
                    user, notification_type, context, None
                )
                if registration and payload:
                    return (
                        push_notifications.send_push_notification(
                            user=user,
                            title=payload["title"],
                            body=payload["body"],
                            url=payload["link_url"],
                            tag=f"curated-not-selected-{registration.pk}",
                            preference_key=notification_type.preference_key,
                        )
                        or {}
                    )

            elif notification_type == NotificationType.CURATED_GROUP_COACH_ALERT:
                event = context.get("event")
                payload = NotificationService._render_inapp_payload(
                    user, notification_type, context, None
                )
                if event and payload:
                    return (
                        push_notifications.send_push_notification(
                            user=user,
                            title=payload["title"],
                            body=payload["body"],
                            url=payload["link_url"],
                            tag=f"curated-coach-alert-{event.pk}",
                            preference_key=notification_type.preference_key,
                        )
                        or {}
                    )

            elif notification_type == NotificationType.CONNECT_WEEK_REQUEST:
                weekly_request = context.get("weekly_request")
                if weekly_request:
                    return (
                        push_notifications.send_connect_week_request_notification(
                            user, weekly_request
                        )
                        or {}
                    )

            elif notification_type == NotificationType.CONNECT_WEEK_REQUEST_REMINDER:
                weekly_request = context.get("weekly_request")
                if weekly_request:
                    return (
                        push_notifications.send_connect_week_request_reminder_notification(
                            user, weekly_request
                        )
                        or {}
                    )

            # For types without specific push functions, use generic
            return {"success": 0, "failed": 0, "total": 0}

        except Exception as e:
            logger.error(f"Push notification error for {notification_type.name}: {e}")
            return {"success": 0, "failed": 1, "total": 1}

    @staticmethod
    def _send_ios_push(
        user,
        notification_type: NotificationType,
        context: dict,
        request: Optional[HttpRequest],
    ) -> dict:
        """Send a native APNS notification using the in-app payload renderer."""
        from . import ios_push

        payload = NotificationService._render_inapp_payload(
            user, notification_type, context, request
        )
        if not payload:
            return {"success": 0, "failed": 0, "total": 0}

        return ios_push.send_native_push_notification(
            user=user,
            title=payload.get("title", ""),
            body=payload.get("body", ""),
            url=payload.get("link_url", "/en/dashboard/"),
            tag=notification_type.value,
            preference_key=notification_type.preference_key,
        ) or {"success": 0, "failed": 0, "total": 0}

    @staticmethod
    def _send_android_push(
        user,
        notification_type: NotificationType,
        context: dict,
        request: Optional[HttpRequest],
    ) -> dict:
        """Send a native FCM notification using the in-app payload renderer."""
        from . import android_push

        payload = NotificationService._render_inapp_payload(
            user, notification_type, context, request
        )
        if not payload:
            return {"success": 0, "failed": 0, "total": 0}

        return android_push.send_native_android_push_notification(
            user=user,
            title=payload.get("title", ""),
            body=payload.get("body", ""),
            url=payload.get("link_url", "/en/dashboard/"),
            tag=notification_type.value,
            preference_key=notification_type.preference_key,
        ) or {"success": 0, "failed": 0, "total": 0}

    @staticmethod
    def _send_email(
        user,
        notification_type: NotificationType,
        context: dict,
        request: Optional[HttpRequest],
    ) -> bool:
        """
        Route to appropriate email function.

        Returns:
            bool: True if email was sent successfully
        """
        from . import email_helpers

        try:
            if notification_type == NotificationType.PROFILE_APPROVED:
                profile = context.get("profile")
                coach_notes = context.get("coach_notes")
                if profile and request:
                    result = email_helpers.send_profile_approved_notification(
                        profile, request, coach_notes=coach_notes
                    )
                    return result == 1

            elif notification_type == NotificationType.PROFILE_REVISION:
                profile = context.get("profile")
                feedback = context.get("feedback", context.get("coach_notes", ""))
                if profile and request:
                    result = email_helpers.send_profile_revision_request(
                        profile, request, feedback=feedback
                    )
                    return result == 1

            elif notification_type == NotificationType.PHOTO_REVISION:
                return (
                    email_helpers.send_photo_revision_request(
                        user,
                        request,
                        feedback=context.get("feedback", ""),
                        photo_field=context.get("photo_field", "photo_1"),
                        reason=context.get("photo_review_reason", ""),
                        photos=context.get("photos"),
                    )
                    == 1
                )

            elif notification_type == NotificationType.PHOTO_REVIEW_RETRACTED:
                return (
                    email_helpers.send_photo_review_retracted_notification(
                        user, request
                    )
                    == 1
                )

            elif notification_type == NotificationType.PHOTO_ORDER_CHANGED:
                return (
                    email_helpers.send_photo_order_changed_notification(
                        user, request, main_changed=context["main_changed"]
                    )
                    == 1
                )

            elif notification_type == NotificationType.PROFILE_REJECTED:
                profile = context.get("profile")
                feedback = context.get("feedback", context.get("coach_notes", ""))
                if profile and request:
                    result = email_helpers.send_profile_rejected_notification(
                        profile, request, reason=feedback
                    )
                    return result == 1

            elif notification_type == NotificationType.PROFILE_RECONTACT:
                profile = context.get("profile")
                coach = context.get("coach")
                if profile and coach and request:
                    result = email_helpers.send_profile_recontact_notification(
                        profile, coach, request
                    )
                    return result == 1

            elif notification_type == NotificationType.NEW_MESSAGE:
                message = context.get("message")
                if message and request:
                    result = email_helpers.send_new_message_notification(
                        user, message, request
                    )
                    return result == 1

            elif notification_type == NotificationType.NEW_CONNECTION:
                connection = context.get("connection")
                requester = context.get("requester")
                if connection and request:
                    result = email_helpers.send_new_connection_request_notification(
                        user, connection, requester, request
                    )
                    return result == 1

            elif notification_type == NotificationType.CONNECTION_ACCEPTED:
                connection = context.get("connection")
                accepter = context.get("accepter")
                if connection and request:
                    result = email_helpers.send_connection_accepted_notification(
                        user, connection, accepter, request
                    )
                    return result == 1

            elif notification_type == NotificationType.MUTUAL_MATCH:
                connection = context.get("connection")
                other_user = context.get("other_user")
                if connection and other_user and request:
                    result = email_helpers.send_mutual_match_email(
                        user, connection, other_user, request
                    )
                    return result == 1

            elif notification_type == NotificationType.EVENT_REMINDER:
                registration = context.get("registration")
                days_until = context.get("days_until", 1)
                # Deliberately NOT gated on `request`. The scheduled sweep
                # (`send_event_reminders`, driven by the EventReminders timer)
                # has no HTTP request, so requiring one meant the day-before
                # email never left the building from the only path that runs
                # unattended — members got a push and an in-app row and nothing
                # in their inbox. `send_event_reminder` builds its URLs and
                # picks the Crush sender without a request.
                if registration:
                    result = email_helpers.send_event_reminder(
                        registration, request, days_until_event=days_until
                    )
                    return result == 1

            elif notification_type == NotificationType.EVENT_REGISTRATION:
                registration = context.get("registration")
                if registration and request:
                    result = email_helpers.send_event_registration_confirmation(
                        registration, request
                    )
                    return result == 1

            elif notification_type == NotificationType.EVENT_WAITLIST:
                registration = context.get("registration")
                if registration and request:
                    result = email_helpers.send_event_waitlist_notification(
                        registration, request
                    )
                    return result == 1

            elif notification_type == NotificationType.EVENT_WAITLIST_PROMOTED:
                registration = context.get("registration")
                # Not gated on `request`, for the same reason as EVENT_REMINDER:
                # two of the three promotion paths are signals with no request,
                # and both helpers build their URLs and send from crush.lu
                # without one.
                if registration:
                    if registration.status == "pending":
                        result = email_helpers.send_event_payment_pending_notification(
                            registration, request
                        )
                    else:
                        result = email_helpers.send_event_registration_confirmation(
                            registration,
                            request,
                            email_type=notification_type.email_preference_key,
                        )
                    return result == 1

            elif notification_type == NotificationType.CURATED_GROUP_COACH_ALERT:
                event = context.get("event")
                if event:
                    result = email_helpers.send_curated_group_coach_alert(
                        user,
                        event,
                        reason=context.get("reason"),
                        count=context.get("count", 0),
                        request=request,
                    )
                    return result == 1

            elif notification_type == NotificationType.CONNECT_WEEK_REQUEST:
                weekly_request = context.get("weekly_request")
                # Not gated on `request`, for the same reason as EVENT_REMINDER:
                # the request is sent from a view today, but the service is
                # also called without one (tests, any future sweep) and the
                # helper builds its URLs and picks the sender by domain.
                if weekly_request:
                    result = email_helpers.send_connect_week_request_notification(
                        user, weekly_request, request
                    )
                    return result == 1

            elif notification_type == NotificationType.CONNECT_WEEK_REQUEST_REMINDER:
                weekly_request = context.get("weekly_request")
                if weekly_request:
                    result = email_helpers.send_connect_week_request_reminder(
                        user, weekly_request, request
                    )
                    return result == 1

            logger.warning(
                f"No email handler for {notification_type.name}, skipping email"
            )
            return False

        except AttributeError as e:
            # Email helper function doesn't exist yet
            logger.warning(f"Email helper not found for {notification_type.name}: {e}")
            return False
        except Exception as e:
            logger.error(f"Email error for {notification_type.name}: {e}")
            return False


# Convenience functions for common notification types
def notify_profile_approved(
    user, profile, coach_notes: str = None, request=None
) -> NotificationResult:
    """Send profile approved notification (once per verification lifecycle).

    Reaching "verified" is observed by several paths — the Verify button, a
    door scan, LuxID — and each of them calls this, so a repeat observation of
    the *same* transition must not resend the welcome email, push and bell row.
    The in-app Notification row is the durable record of the first delivery.

    A rejection ends that lifecycle. When a coach door-rejects a member and
    later overturns it in person, the second approval is a genuinely new
    transition and MUST be delivered: the member has just been told they were
    rejected, and leaving them to discover the reversal on their own is a
    worse silence than the duplicate this guard exists to prevent. So an
    approval is suppressed only when no rejection notice followed the last one.

    Best-effort in one direction: the door's rejection notify is itself wrapped
    in try/except, so a failure there leaves no rejected row and the following
    re-approval is suppressed. That is strictly rarer than notifying nobody at
    all, which is what an unscoped guard did on every overturned rejection.

    The read below decides the common case; it cannot decide a concurrent one,
    because a bulk admin action and a door scan can both read "not yet sent"
    before either writes. So the lifecycle it identifies is also handed to
    notify() as a claim token, and the database settles the tie.
    """
    from .models import Notification

    lifecycle_key = None

    try:
        last_approved = (
            Notification.objects.filter(
                user=user,
                notification_type=NotificationType.PROFILE_APPROVED.value,
            )
            .order_by("-created_at")
            .first()
        )
        last_rejected = (
            Notification.objects.filter(
                user=user,
                notification_type=NotificationType.PROFILE_REJECTED.value,
            )
            .order_by("-created_at")
            .first()
        )
        already_notified = last_approved is not None and not (
            last_rejected is not None
            and last_rejected.created_at > last_approved.created_at
        )
        # Names the lifecycle rather than the user: the rejection that reopened
        # it, or a sentinel for a member who has never been rejected. Two
        # racing approvals of the SAME transition compute the same key and
        # collide; a genuine re-approval after a new rejection computes a
        # different one and is allowed through. Uses pk, not created_at, so
        # the key survives two rows landing in the same clock tick.
        lifecycle_key = f"lifecycle:{last_rejected.pk if last_rejected else 0}"
    except Exception as e:
        # The dedupe guard is best-effort: if the check itself fails, send as
        # before rather than silently dropping a first-time notification.
        logger.error(f"Dedupe check failed for profile_approved notification: {e}")
        already_notified = False

    if already_notified:
        logger.info(
            f"Skipping duplicate profile_approved notification for {user.username}"
        )
        result = NotificationResult()
        result.email_skipped_reason = "duplicate"
        return result

    return NotificationService.notify(
        user=user,
        dedupe_key=lifecycle_key,
        notification_type=NotificationType.PROFILE_APPROVED,
        context={"profile": profile, "coach_notes": coach_notes},
        request=request,
    )


def notify_profile_revision(
    user, profile, feedback: str, request=None
) -> NotificationResult:
    """Send profile revision request notification."""
    return NotificationService.notify(
        user=user,
        notification_type=NotificationType.PROFILE_REVISION,
        context={"profile": profile, "feedback": feedback},
        request=request,
    )


def _photo_revision_photos(context):
    """The photos a PHOTO_REVISION notice covers (single-photo context too)."""
    return context.get("photos") or [
        {
            "photo_field": context.get("photo_field", "photo_1"),
            "reason": context.get("photo_review_reason", ""),
        }
    ]


def _photo_order_changed_text(main_changed):
    """Title and body of a PHOTO_ORDER_CHANGED notice, in the active language
    (bell, push and email share them)."""
    from django.utils.translation import gettext as _

    if main_changed:
        return (
            _("Your coach chose your main photo"),
            _(
                "Your coach made another of your photos your main photo, the "
                "one members see first. You can change your photos at any "
                "time in your profile."
            ),
        )
    return (
        _("Your coach changed the order of your photos"),
        _(
            "Your coach changed the order of your photos. You can change "
            "your photos at any time in your profile."
        ),
    )


def notify_photo_order_changed(
    user, *, photo_swap_id, main_changed, request=None
) -> NotificationResult:
    """Tell a member a coach swapped two of their photos (services/photo_order).

    Deduped per swap, which also writes the bell row before push and email:
    it is the guaranteed record of a change someone else made to their
    profile.
    """
    return NotificationService.notify(
        user=user,
        notification_type=NotificationType.PHOTO_ORDER_CHANGED,
        context={"photo_swap_id": photo_swap_id, "main_changed": main_changed},
        request=request,
        dedupe_key=f"photo-swap:{photo_swap_id}",
    )


def notify_photo_revision(
    user,
    feedback: str = "",
    request=None,
    *,
    photo_review_log_id,
    photo_field="photo_1",
    photo_review_reason="",
    photos=None,
) -> NotificationResult:
    """Ask for replacement photos after a coach photo review.

    ``photos`` lists every photo of the reviewed member card as
    ``{"photo_field", "reason"}``; one card sends one notice. Deduped per
    review (its lowest log id), so Undo can find and retract exactly it.
    """
    return NotificationService.notify(
        user=user,
        notification_type=NotificationType.PHOTO_REVISION,
        context={
            "feedback": feedback,
            "photo_review_log_id": photo_review_log_id,
            "photo_field": photo_field,
            "photo_review_reason": photo_review_reason,
            "photos": photos or [],
        },
        request=request,
        dedupe_key=f"photo-review:{photo_review_log_id}:revision",
    )


def notify_profile_rejected(
    user, profile, feedback: str, request=None
) -> NotificationResult:
    """Send profile rejected notification."""
    return NotificationService.notify(
        user=user,
        notification_type=NotificationType.PROFILE_REJECTED,
        context={"profile": profile, "feedback": feedback},
        request=request,
    )


def notify_new_message(recipient, message, request=None) -> NotificationResult:
    """Send new message notification."""
    return NotificationService.notify(
        user=recipient,
        notification_type=NotificationType.NEW_MESSAGE,
        context={"message": message},
        request=request,
    )


def notify_new_connection(
    recipient, connection, requester, request=None
) -> NotificationResult:
    """Send new connection request notification."""
    return NotificationService.notify(
        user=recipient,
        notification_type=NotificationType.NEW_CONNECTION,
        context={"connection": connection, "requester": requester},
        request=request,
    )


def notify_connection_accepted(
    recipient, connection, accepter, request=None
) -> NotificationResult:
    """Send connection accepted notification."""
    return NotificationService.notify(
        user=recipient,
        notification_type=NotificationType.CONNECTION_ACCEPTED,
        context={"connection": connection, "accepter": accepter},
        request=request,
    )


def notify_mutual_match(
    user, other_user, connection, request=None
) -> NotificationResult:
    """
    Send "It's a Match!" notification when both attendees independently
    requested a connection. Use this in place of notify_connection_accepted
    when the fast-track mutual flow is triggered.
    """
    return NotificationService.notify(
        user=user,
        notification_type=NotificationType.MUTUAL_MATCH,
        context={"connection": connection, "other_user": other_user},
        request=request,
    )


def notify_connect_week_request(
    recipient, weekly_request, request=None
) -> NotificationResult:
    """Tell the recipient of a Connect Week request that someone chose them.

    Email + push + bell, rendered in the *recipient's* language. Until this
    existed the recipient got a bell row only, rendered in whatever locale
    the sender's view had active; on prod (2026-09-17) 17 of 24 requests
    expired without the recipient ever seeing them.

    WhatsApp is a fourth, optional channel (see
    ``send_connect_week_request_whatsapp``): it is attempted after the
    others and its failure is recorded on the result, never raised.
    """
    result = NotificationService.notify(
        user=recipient,
        notification_type=NotificationType.CONNECT_WEEK_REQUEST,
        context={"weekly_request": weekly_request},
        request=request,
    )
    try:
        send_connect_week_request_whatsapp(recipient, weekly_request)
    except Exception as e:  # noqa: BLE001 — a paid side channel must never block
        logger.error("WhatsApp Connect Week request send crashed: %s", e)
        result.errors.append(f"WhatsApp error: {e}")
    return result


def connect_week_request_reminder_key(weekly_request) -> str:
    """The reminder's once-only claim token on the recipient's bell row."""
    return f"weekly-request:{weekly_request.pk}"


def notify_connect_week_request_reminder(
    recipient, weekly_request
) -> NotificationResult:
    """Remind the recipient once that a Connect Week request is still open.

    Email + push + bell in the recipient's language. The bell row is the
    once-only claim (``dedupe_key``): overlapping sweeps agree in the database
    on who delivers, and the loser returns ``deduped`` having sent nothing.
    No WhatsApp: the paid template is for the request itself.
    """
    return NotificationService.notify(
        user=recipient,
        notification_type=NotificationType.CONNECT_WEEK_REQUEST_REMINDER,
        context={"weekly_request": weekly_request},
        dedupe_key=connect_week_request_reminder_key(weekly_request),
    )


def send_connect_week_request_whatsapp(recipient, weekly_request):
    """WhatsApp Utility-template send for a received Connect Week request.

    Off until ``WHATSAPP_CONNECT_REQUEST_TEMPLATE`` names an APPROVED Meta
    Utility template (en/de/fr). Then it goes only to members who ticked
    "Enable WhatsApp Notifications" in account settings (the copy there
    promises "match alerts" — this is one), are not unsubscribed from
    everything, and have a verified number Meta has not flagged as
    off-WhatsApp. Reuses the hub's Meta sender so the send lands in the
    same ``WhatsAppMessage`` ledger the webhook updates, attributed to the
    platform (an active superuser — same fallback the campaign dispatcher
    uses; the requester is a member, not a sender identity).

    Returns the ``WhatsAppMessage`` row, or ``None`` when skipped.
    """
    from django.conf import settings

    template_name = getattr(settings, "WHATSAPP_CONNECT_REQUEST_TEMPLATE", "")
    if not template_name:
        return None

    from django.contrib.auth import get_user_model

    from hub.whatsapp_service import meta_settings_ok, send_whatsapp_template

    from .models import EmailPreference
    from .services.whatsapp import can_send_whatsapp
    from .utils.i18n import get_user_preferred_language

    if not meta_settings_ok():
        return None
    prefs = EmailPreference.get_or_create_for_user(recipient)
    if not prefs.whatsapp_opt_in or prefs.unsubscribed_all:
        return None
    profile = getattr(recipient, "crushprofile", None)
    if not can_send_whatsapp(profile):
        return None

    sender = (
        get_user_model()
        .objects.filter(is_superuser=True, is_active=True)
        .order_by("pk")
        .first()
    )
    if sender is None:
        logger.warning(
            "WhatsApp Connect Week request skipped: no active superuser to attribute the send to"
        )
        return None

    requester = weekly_request.requester
    requester_name = (
        requester.crushprofile.display_name
        if hasattr(requester, "crushprofile")
        else requester.first_name
    )
    return send_whatsapp_template(
        sender=sender,
        recipient=profile.phone_number,
        template_name=template_name,
        language=get_user_preferred_language(user=recipient, default="en"),
        # Meta rejects a template whose body parameter is an empty string
        # (the send comes back FAILED), and social signups can carry a blank
        # first_name — display_name always resolves to something.
        parameters={
            "1": (recipient.first_name or "").strip() or profile.display_name,
            "2": requester_name,
        },
    )


def notify_event_reminder(
    user, registration, event, days_until: int = 1, request=None
) -> NotificationResult:
    """Send event reminder notification."""
    return NotificationService.notify(
        user=user,
        notification_type=NotificationType.EVENT_REMINDER,
        context={
            "registration": registration,
            "event": event,
            "days_until": days_until,
        },
        request=request,
    )


def announce_waitlist_promotions(registrations) -> None:
    """Tell members the waitlist just gave them a seat: bell now, the rest on commit.

    Called by every automatic promotion path inside the transaction that saved
    the promoted rows. The bell rows and their "bell" outcome are written
    here, so they commit or roll back with the seats. Written from an
    on_commit callback, they queued behind the Apple and Google Wallet
    refreshes each promoted row's save schedules; production runs callbacks
    inline in the request, so slow wallet calls could use up the worker's time
    before any bell existed, leaving a committed seat unannounced.

    Email and push wait for the commit, so nobody hears about a seat a
    rollback takes back. Never given a request: the notice is about another
    member, and nothing of the request that freed the seat may shape it.
    """
    from django.db import transaction

    from .models.booking_notices import BookingNotice
    from .services import booking_notices

    promoted = list(registrations)
    bells = write_waitlist_promotion_bells(promoted)
    # With the outbox on, email and push are durable rows that commit with the
    # seats: tried once after commit, then retried by the dispatch timer.
    queued = {}
    for registration in promoted:
        notice = booking_notices.record(
            BookingNotice.Kind.WAITLIST_PROMOTED,
            registration,
            payload={"promoted_at": str(registration.waitlist_promoted_at)},
            discriminator=registration.waitlist_promoted_at,
        )
        if notice is not None:
            queued[registration.pk] = notice
    if queued:
        transaction.on_commit(
            lambda: booking_notices.deliver_now(list(queued.values())), robust=True
        )
    promoted = [r for r in promoted if r.pk not in queued]
    if not promoted:
        return
    # Robust: the seats have committed by the time this runs, and anything it
    # raises would otherwise escape into the request that freed the seat,
    # failing it before the canceller's own cancellation email.
    transaction.on_commit(
        lambda: notify_waitlist_promotions(promoted, bells_written=bells),
        robust=True,
    )


def notify_waitlist_promotion(
    registration, *, bell_written=False, deadline=None
) -> Optional[NotificationResult]:
    """Tell a member the waitlist just gave them a seat: email, push and bell.

    Runs once the promotion has committed. The bell row is always written,
    normally already by announce_waitlist_promotions (``bell_written``), so
    only email and push are left to send; the email ignores the
    event-reminders toggle but honours the ban and the master unsubscribe
    (TRANSACTIONAL_EMAIL_TYPES); push follows each device's event-reminders
    switch. Before this, promotions were email-only behind the reminders
    toggle, and on 2026-10-10 a member promoted into event 27 held a seat
    without ever being told.

    Best-effort: the promotion has already committed, so a notification
    failure is logged and swallowed, never raised. What reached the member is
    recorded on the registration for the coach event page.

    Email and push share one wall-clock ``deadline`` (default: now plus
    WAITLIST_PROMOTION_NOTICE_BUDGET_SECONDS), because this runs inside the
    request that freed the seat, ahead of the canceller's own email. The email
    goes first: it is the transactional channel, and slow push providers must
    not spend its time. A channel the deadline skips leaves a weaker outcome
    for the coach page to flag.

    The row and its event are re-read first: in a batch, a member can cancel
    (or staff can withdraw the seat, or cancel or unpublish the event, or it
    can start) while earlier members are still being notified, and nobody may
    be told about a seat that is already gone.
    """
    from django.conf import settings
    from django.utils import translation

    from .models import EventRegistration
    from .models.events import SEAT_HOLDING_STATUSES

    current = (
        EventRegistration.objects.select_related("event", "user__crushprofile")
        .filter(
            pk=registration.pk,
            waitlist_promoted_at=registration.waitlist_promoted_at,
            status__in=SEAT_HOLDING_STATUSES,
        )
        .first()
    )
    # The same event test every promotion path applies before promoting.
    if current is None or not current.event.accepts_waitlist_promotion:
        logger.info(
            "Skipping waitlist promotion notice for registration %s: the seat "
            "from this promotion is no longer held, or its event no longer "
            "takes promotions",
            registration.pk,
        )
        return None
    # Delivered from the row and event as they are now: the payment ask or
    # the confirmation, and the title, time and fee staff may have edited
    # while earlier members of a batch were being notified.
    registration = current

    if deadline is None:
        deadline = time.monotonic() + getattr(
            settings, "WAITLIST_PROMOTION_NOTICE_BUDGET_SECONDS", 30.0
        )
    notice = EventRegistration.PromotionNotice
    emailed = False

    def record_email():
        # Recorded before push starts: a push that hangs until the worker
        # dies would otherwise leave coaches told that only the bell reached
        # a member who has the email.
        nonlocal emailed
        emailed = True
        _record_promotion_notice(registration, notice.EMAIL)

    try:
        # Every channel falls back to the active language for a member with
        # no stored one (no CrushProfile), and this runs inside the request
        # that freed the seat: without the pin, a French canceller's notice
        # would reach the promoted member in French.
        with translation.override(settings.LANGUAGE_CODE):
            result = NotificationService.notify(
                user=registration.user,
                notification_type=NotificationType.EVENT_WAITLIST_PROMOTED,
                context={"registration": registration, "event": registration.event},
                # The bell is the one record every promoted member gets; if
                # the batch could not write it, write it before a slow push or
                # email can hang until the worker dies.
                inapp_first=True,
                write_inapp=not bell_written,
                deadline=deadline,
                email_first=True,
                on_email_sent=record_email,
            )
    except Exception as exc:
        logger.error(
            "Failed to notify waitlist promotion for registration %s: %s",
            registration.pk,
            type(exc).__name__,
        )
        if not emailed:
            _record_promotion_notice(
                registration, notice.BELL if bell_written else notice.FAILED
            )
        return None

    if result.email_sent:
        outcome = notice.EMAIL
    elif result.push_success_count:
        outcome = notice.PUSH
    elif result.inapp_created or bell_written:
        outcome = notice.BELL
    else:
        outcome = notice.FAILED
    _record_promotion_notice(registration, outcome)

    logger.info(
        "Waitlist promotion notice for registration %s: email_sent=%s "
        "push_sent=%s bell=%s",
        registration.pk,
        result.email_sent,
        result.push_success_count,
        result.inapp_created or bell_written,
    )
    return result


def notify_waitlist_promotions(registrations, bells_written=frozenset()) -> None:
    """Email and push a committed batch without letting it outgrow the request.

    A capacity increase can promote many members at once, and on_commit
    callbacks run inside the request (production has no task worker). The
    bells are already written (``bells_written``, by
    announce_waitlist_promotions); anyone that pass missed gets one here first,
    in the same constant queries and with no network, so neither a large batch
    nor a member whose push or email hangs until the worker is killed can cost
    later members their bell. Email and push then go out until
    WAITLIST_PROMOTION_NOTICE_BUDGET_SECONDS runs out; anyone after that keeps
    the bell only, and their registrations are logged at ERROR so staff can
    reach them. The same deadline is forwarded into each member's notice and
    checked before every channel, so only a channel already running (bounded
    by its own timeout or fan-out budget) can overrun it.
    """
    from django.conf import settings

    from .models import EventRegistration
    from .models.events import SEAT_HOLDING_STATUSES

    stored = {
        row.pk: row
        for row in EventRegistration.objects.select_related(
            "user__crushprofile", "event"
        ).filter(pk__in=[r.pk for r in registrations], status__in=SEAT_HOLDING_STATUSES)
    }
    # Promotion order, and only rows still holding the seat from this
    # promotion (a stored row with another timestamp belongs to a newer one).
    promoted = [
        stored[r.pk]
        for r in registrations
        if r.pk in stored
        and stored[r.pk].waitlist_promoted_at == r.waitlist_promoted_at
    ]
    missed = [r for r in promoted if r.pk not in bells_written]
    if missed:
        bells_written = set(bells_written) | write_waitlist_promotion_bells(missed)

    budget = getattr(settings, "WAITLIST_PROMOTION_NOTICE_BUDGET_SECONDS", 30.0)
    deadline = time.monotonic() + budget
    for index, registration in enumerate(promoted):
        if time.monotonic() >= deadline:
            logger.error(
                "Waitlist promotion notice budget (%ss) ran out after %s of %s "
                "member(s); bell only for registrations %s",
                budget,
                index,
                len(promoted),
                [late.pk for late in promoted[index:]],
            )
            return
        notify_waitlist_promotion(
            registration,
            bell_written=registration.pk in bells_written,
            deadline=deadline,
        )


def _record_promotion_notice(registration, outcome) -> None:
    """Store what reached the promoted member, for the coach event page.

    A queryset update, never save(): this runs inside an on_commit callback,
    and a save would re-enter the EventRegistration signal stack. Scoped to
    this promotion's timestamp, so a late callback from an earlier promotion
    of the same reused row cannot overwrite a newer promotion's outcome.
    """
    from .models import EventRegistration

    try:
        EventRegistration.objects.filter(
            pk=registration.pk,
            waitlist_promoted_at=registration.waitlist_promoted_at,
        ).update(promotion_notice=outcome)
    except Exception as exc:
        logger.error(
            "Failed recording promotion notice for registration %s: %s",
            registration.pk,
            type(exc).__name__,
        )


def write_waitlist_promotion_bells(registrations) -> set:
    """Write a batch's bell rows and record "bell", in constant queries.

    One read (users, profiles and events preloaded, since each bell renders in
    its member's language), one insert and one update, all inside a savepoint:
    this runs inside the promotion's transaction, and a failed write must roll
    back alone, never taking the seats with it. No email, no push, no network;
    the outcome is upgraded once email or push gets through. Returns the pks
    whose row was written; anyone else gets the bell from notify() instead.
    """
    from django.conf import settings
    from django.db import transaction
    from django.db.models import Q
    from django.utils import translation

    from .models import EventRegistration, Notification

    try:
        # The member's own language, never the request's: see
        # notify_waitlist_promotion.
        with transaction.atomic(), translation.override(settings.LANGUAGE_CODE):
            stored = EventRegistration.objects.select_related(
                "user__crushprofile", "event"
            ).in_bulk([r.pk for r in registrations])
            rows, written = [], []
            for registration in registrations:
                registration = stored.get(registration.pk)
                if registration is None:
                    continue
                try:
                    payload = NotificationService._render_inapp_payload(
                        registration.user,
                        NotificationType.EVENT_WAITLIST_PROMOTED,
                        {"registration": registration, "event": registration.event},
                        None,
                    )
                except Exception as exc:
                    logger.error(
                        "Failed rendering waitlist promotion bell for "
                        "registration %s: %s",
                        registration.pk,
                        type(exc).__name__,
                    )
                    continue
                rows.append(
                    Notification(
                        user=registration.user,
                        notification_type=(
                            NotificationType.EVENT_WAITLIST_PROMOTED.value
                        ),
                        title=str(payload.get("title", ""))[:200],
                        body=str(payload.get("body", "")),
                        link_url=payload.get("link_url", ""),
                        metadata=payload.get("metadata", {}) or {},
                    )
                )
                written.append(registration)
            if not rows:
                return set()

            Notification.objects.bulk_create(rows)
            # Scoped per row to its promotion timestamp, like
            # _record_promotion_notice.
            this_promotion = Q()
            for registration in written:
                this_promotion |= Q(
                    pk=registration.pk,
                    waitlist_promoted_at=registration.waitlist_promoted_at,
                )
            EventRegistration.objects.filter(this_promotion).update(
                promotion_notice=EventRegistration.PromotionNotice.BELL
            )
    except Exception as exc:
        logger.error(
            "Failed writing %s waitlist promotion bells: %s",
            len(registrations),
            type(exc).__name__,
        )
        return set()
    return {registration.pk for registration in written}


def notify_profile_recontact(user, profile, coach, request=None) -> NotificationResult:
    """Send notification when coach needs user to recontact them."""
    return NotificationService.notify(
        user=user,
        notification_type=NotificationType.PROFILE_RECONTACT,
        context={"profile": profile, "coach": coach},
        request=request,
    )


def notify_report_filed(report) -> int:
    """Alert staff (in-app bell) that a member filed a report.

    Reports land in the admin moderation queue; this just makes sure a human is
    nudged toward it. Best-effort — a notification failure must never block the
    report from being saved. Returns the number of staff notified.
    """
    from django.contrib.auth.models import User
    from django.urls import NoReverseMatch, reverse

    from .models import Notification

    try:
        link_url = reverse("crush_admin:crush_lu_userreport_changelist")
    except NoReverseMatch:
        link_url = ""

    reporter_name = report.reporter.first_name or report.reporter.username
    notified = 0
    # Never notify the reporter or the reported account — if the reported user
    # is staff (e.g. a coach), alerting them (with the reporter's name) would
    # reveal who reported them and invite retaliation.
    staff_qs = User.objects.filter(is_staff=True, is_active=True).exclude(
        pk__in=[report.reporter_id, report.reported_user_id]
    )
    for staff in staff_qs:
        try:
            Notification.objects.create(
                user=staff,
                notification_type="user_report_filed",
                title="New member report",
                body=f"{reporter_name} reported a member ({report.get_reason_display()}).",
                link_url=link_url,
                metadata={"report_id": report.pk},
            )
            notified += 1
        except Exception:
            logger.exception(
                "Failed writing report notification for staff %s", staff.pk
            )
    return notified


def notify_gift_reported(gift) -> int:
    """Alert staff (in-app bell) that a gift recipient declined/reported a gift.

    Same channel as ``notify_report_filed``: the recipient of a Wonderland gift
    pressed "This isn't for me / Report" on the landing page. A coach should
    look at the sender. Returns the number of staff notified; ``gift_report``
    rolls the expiry back when that is 0, so the report can be retried.
    """
    from django.contrib.auth.models import User
    from django.db import transaction
    from django.urls import NoReverseMatch, reverse

    from .models import Notification

    try:
        link_url = reverse("crush_admin:crush_lu_journeygift_change", args=[gift.pk])
    except NoReverseMatch:
        link_url = ""

    sender_name = gift.sender.first_name or gift.sender.username
    notified = 0
    # Never alert the sender, even if they are staff.
    staff_qs = User.objects.filter(is_staff=True, is_active=True).exclude(
        pk=gift.sender_id
    )
    for staff in staff_qs:
        try:
            # Savepoint per write: gift_report calls this inside its atomic
            # block, and one failed INSERT must not poison the others.
            with transaction.atomic():
                Notification.objects.create(
                    user=staff,
                    notification_type="journey_gift_reported",
                    title="Journey gift reported",
                    body=(
                        f"The recipient of a gift from {sender_name} "
                        f"({gift.gift_code}) said it wasn't for them."
                    ),
                    link_url=link_url,
                    metadata={"gift_id": gift.pk, "sender_id": gift.sender_id},
                )
            notified += 1
        except Exception:
            logger.exception(
                "Failed writing gift-report notification for staff %s", staff.pk
            )
    return notified
