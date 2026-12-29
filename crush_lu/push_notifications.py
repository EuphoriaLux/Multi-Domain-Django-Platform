"""
Crush.lu Push Notification Utilities
Handles Web Push API notifications for PWA users
"""

import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from django.conf import settings
from django.urls import reverse
from django.utils.translation import override, gettext as _
from pywebpush import webpush, WebPushException
from .services.push_endpoints import (
    InvalidPushEndpoint,
    push_transport,
    retire_invalid_subscription,
)
from .models import PushSubscription
from .utils.i18n import get_user_preferred_language

logger = logging.getLogger(__name__)


def get_user_language(user):
    """
    Get user's preferred language from their CrushProfile.

    Args:
        user: Django User object

    Returns:
        Language code ('en', 'de', 'fr') - defaults to 'en'
    """
    return get_user_preferred_language(user=user, default="en")


@contextmanager
def user_language_context(user):
    """
    Context manager for user's preferred language.

    Uses override() to ensure thread-safety in production environments
    where Gunicorn workers handle multiple requests per thread.

    Usage:
        with user_language_context(user):
            title = _("Hello")
            url = reverse('crush_lu:dashboard')

    Args:
        user: Django User object

    Yields:
        Language code that was activated
    """
    lang = get_user_language(user)
    with override(lang):
        yield lang


def get_user_language_url(user, url_name, **kwargs):
    """
    Get a language-prefixed URL based on user's preferred language.

    Uses override() context manager for thread-safety.

    Args:
        user: Django User object
        url_name: The URL name to reverse (e.g., 'crush_lu:dashboard')
        **kwargs: Additional arguments for reverse()
    """
    with user_language_context(user):
        return reverse(url_name, **kwargs)


# Part of the user agent of the web subscriptions that the app on the member's
# phone has already served, see without_web_push_to.
_served_by_app = ContextVar("web_push_served_by_app", default="")


@contextmanager
def without_web_push_to(phone):
    """Leave out the browsers and web apps on this kind of phone ("Android").

    A member with the store app and the old web app would get every
    notification twice, also after removing the web app: its subscription
    belongs to the browser. An empty ``phone`` leaves out nothing.
    """
    token = _served_by_app.set(phone)
    try:
        yield
    finally:
        _served_by_app.reset(token)


def send_push_notification(
    user,
    title,
    body,
    url="/",
    tag="crush-notification",
    icon=None,
    badge=None,
    preference_key=None,
):
    """
    Send a push notification to a user's subscribed devices.

    Args:
        user: Django User object
        title: Notification title
        body: Notification message body
        url: URL to open when notification is clicked (default: '/')
        tag: Notification tag for grouping (default: 'crush-notification')
        icon: Icon URL (default: Crush.lu logo)
        badge: Badge icon URL (default: Crush.lu badge)
        preference_key: Optional per-subscription preference suffix (e.g.
            'profile_updates'). When given, only subscriptions with
            notify_<preference_key>=True are sent to. Callers used to check the
            preference themselves with .exists() and then call this, which
            answered *whether* to notify but never *where*: a member with one
            opted-in and one opted-out device got it on both. Same idiom and
            same argument name as ios_push/android_push, which already filter
            this way. Left None (campaigns, the test push) it means "every
            enabled subscription", which is those callers' intent.

    Returns:
        dict: {
            'success': int,  # Number of successful sends
            'failed': int,   # Number of failed sends
            'total': int     # Total subscriptions selected for delivery
        }
    """

    # Validate VAPID configuration
    if not hasattr(settings, "VAPID_PRIVATE_KEY") or not settings.VAPID_PRIVATE_KEY:
        logger.error("VAPID_PRIVATE_KEY not configured in settings")
        return {"success": 0, "failed": 0, "total": 0}

    if not hasattr(settings, "VAPID_PUBLIC_KEY") or not settings.VAPID_PUBLIC_KEY:
        logger.error("VAPID_PUBLIC_KEY not configured in settings")
        return {"success": 0, "failed": 0, "total": 0}

    # Active subscriptions for this user, narrowed to the ones that opted in to
    # this kind of notification when the caller named a preference.
    subscriptions = PushSubscription.objects.filter(user=user, enabled=True)
    if preference_key:
        subscriptions = subscriptions.filter(**{f"notify_{preference_key}": True})
    if served := _served_by_app.get():
        subscriptions = subscriptions.exclude(user_agent__contains=served)

    total = subscriptions.count()
    if not total:
        logger.info(f"No active push subscriptions for user {user.username}")
        return {"success": 0, "failed": 0, "total": 0}

    # Prepare notification payload
    payload = {
        "title": title,
        "body": body,
        "url": url,
        "tag": tag,
        "icon": icon or "/static/crush_lu/icons/icon-192x192.png",
        "badge": badge or "/static/crush_lu/icons/icon-72x72.png",
    }

    # Track results
    success_count = 0
    failed_count = 0

    # Bound the fan-out. There is no background worker in production
    # (DJANGO_TASKS_BACKEND is unset, so TASKS runs ImmediateBackend), so this
    # loop runs inside the request that triggered it — at the door, that is a
    # coach whose rejection has ALREADY committed. Each webpush() is an HTTP
    # call to a third-party service that can hang, so the count is not itself a
    # bound: the deadline is. Checked before each send, so a slow provider
    # costs at most one in-flight call past the budget.
    limit = getattr(settings, "CRUSH_PUSH_FANOUT_LIMIT", 10)
    budget = getattr(settings, "CRUSH_PUSH_FANOUT_BUDGET_SECONDS", 10.0)
    send_timeout = getattr(settings, "CRUSH_PUSH_SEND_TIMEOUT_SECONDS", 10.0)
    deadline = time.monotonic() + budget
    attempted = 0

    # Send to each subscription
    for subscription in subscriptions[:limit]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        attempted += 1
        try:
            # Checking the deadline between sends only bounds the loop if each
            # send is itself bounded — pywebpush defaults to timeout=None, so
            # one unresponsive push endpoint could hang past the budget by an
            # arbitrary amount and take the whole gunicorn window with it. Same
            # reason PASSKIT forwards its deadline into the per-device call.
            # httpx (iOS) and requests (Android) already carry their own 10s.
            call_timeout = max(0.1, min(send_timeout, remaining))
            # Prepare subscription info for pywebpush
            subscription_info = {
                "endpoint": subscription.endpoint,
                "keys": {
                    "p256dh": subscription.p256dh_key,
                    "auth": subscription.auth_key,
                },
            }

            # Send the push notification
            with push_transport(subscription.endpoint) as session:
                webpush(
                    requests_session=session,
                    subscription_info=subscription_info,
                    data=json.dumps(payload),
                    vapid_private_key=settings.VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": f"mailto:{settings.VAPID_ADMIN_EMAIL}"},
                    timeout=call_timeout,
                )

            # Mark success
            subscription.mark_success()
            success_count += 1
            logger.info(
                f"Push notification sent to {user.username} ({subscription.device_name})"
            )

        except InvalidPushEndpoint:
            logger.warning(
                "Rejected endpoint for push subscription %s", subscription.pk
            )
            retire_invalid_subscription(subscription)
            failed_count += 1

        except WebPushException as e:
            # Handle push errors (expired subscription, etc.)
            logger.warning(f"WebPush failed for {user.username}: {e}")
            # 410 Gone = subscription permanently invalid, delete immediately
            if e.response is not None and e.response.status_code == 410:
                logger.info(
                    f"Deleting expired subscription for {user.username} ({subscription.device_name})"
                )
                subscription.delete()
            else:
                subscription.mark_failure()  # Auto-deletes after 5 failures
            failed_count += 1

        except Exception as e:
            # Catch-all for unexpected errors
            logger.error(f"Unexpected error sending push to {user.username}: {e}")
            failed_count += 1

    skipped = total - attempted
    if skipped > 0:
        # Never silent: the member still gets the in-app bell row, and these
        # devices are reachable again on the next notification. A recurring
        # skip here means a member is carrying dead endpoints or the push
        # provider is slow — both worth seeing before a member complains.
        logger.warning(
            "Push fan-out for %s bounded: sent to %s of %s subscription(s), "
            "%s skipped (limit=%s, budget=%ss)",
            user.username,
            attempted,
            total,
            skipped,
            limit,
            budget,
        )

    return {
        "success": success_count,
        "failed": failed_count,
        "total": total,
        "skipped": skipped,
    }


def send_push_to_subscription(
    subscription, title, body, url="/", tag="crush-notification", icon=None, badge=None
):
    """
    Send a push notification to a specific subscription (single device).

    Args:
        subscription: PushSubscription object
        title: Notification title
        body: Notification message body
        url: URL to open when notification is clicked (default: '/')
        tag: Notification tag for grouping (default: 'crush-notification')
        icon: Icon URL (default: Crush.lu logo)
        badge: Badge icon URL (default: Crush.lu badge)

    Returns:
        dict: {
            'success': bool,  # Whether send was successful
            'error': str      # Error message if failed
        }
    """
    # Validate VAPID configuration
    if not hasattr(settings, "VAPID_PRIVATE_KEY") or not settings.VAPID_PRIVATE_KEY:
        logger.error("VAPID_PRIVATE_KEY not configured in settings")
        return {"success": False, "error": "VAPID not configured"}

    if not hasattr(settings, "VAPID_PUBLIC_KEY") or not settings.VAPID_PUBLIC_KEY:
        logger.error("VAPID_PUBLIC_KEY not configured in settings")
        return {"success": False, "error": "VAPID not configured"}

    # Check if subscription is enabled
    if not subscription.enabled:
        return {"success": False, "error": "Subscription is disabled"}

    # Prepare notification payload
    payload = {
        "title": title,
        "body": body,
        "url": url,
        "tag": tag,
        "icon": icon or "/static/crush_lu/icons/icon-192x192.png",
        "badge": badge or "/static/crush_lu/icons/icon-72x72.png",
    }

    try:
        # Prepare subscription info for pywebpush
        subscription_info = {
            "endpoint": subscription.endpoint,
            "keys": {"p256dh": subscription.p256dh_key, "auth": subscription.auth_key},
        }

        # Send the push notification. One device, so there is no fan-out to
        # bound — but pywebpush still defaults to timeout=None, and this runs
        # in a request like everything else.
        with push_transport(subscription.endpoint) as session:
            webpush(
                requests_session=session,
                subscription_info=subscription_info,
                data=json.dumps(payload),
                vapid_private_key=settings.VAPID_PRIVATE_KEY,
                vapid_claims={"sub": f"mailto:{settings.VAPID_ADMIN_EMAIL}"},
                timeout=getattr(settings, "CRUSH_PUSH_SEND_TIMEOUT_SECONDS", 10.0),
            )

        # Mark success
        subscription.mark_success()
        logger.info(
            f"Push notification sent to {subscription.user.username} ({subscription.device_name})"
        )
        return {"success": True, "error": None}

    except InvalidPushEndpoint as e:
        logger.warning("Rejected endpoint for push subscription %s", subscription.pk)
        retire_invalid_subscription(subscription)
        return {"success": False, "error": str(e)}

    except WebPushException as e:
        # Handle push errors (expired subscription, etc.)
        logger.warning(f"WebPush failed for {subscription.user.username}: {e}")
        subscription.mark_failure()
        return {"success": False, "error": str(e)}

    except Exception as e:
        # Catch-all for unexpected errors
        logger.error(
            f"Unexpected error sending push to {subscription.user.username}: {e}"
        )
        return {"success": False, "error": str(e)}


def send_event_reminder(user, event):
    """
    Send event reminder notification.

    Args:
        user: Django User object
        event: MeetupEvent object
    """
    # Check if user wants event reminders
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_event_reminders=True
    )
    if not subscriptions.exists():
        return

    # Use context manager for thread-safe language activation
    with user_language_context(user):
        title = _("Event Tomorrow: %(event_title)s") % {"event_title": event.title}
        body = _("Don't forget! %(event_title)s starts at %(time)s. See you there!") % {
            "event_title": event.title,
            "time": event.date_time.strftime("%H:%M"),
        }

    # Use helper for language-prefixed URL
    url = get_user_language_url(
        user, "crush_lu:event_detail", kwargs={"event_id": event.id}
    )

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag=f"event-reminder-{event.id}",
        preference_key="event_reminders",
    )


def send_new_connection_notification(user, connection):
    """
    Send notification when someone wants to connect.

    Args:
        user: Django User object (recipient)
        connection: EventConnection object
    """
    # Check if user wants connection notifications
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_new_connections=True
    )
    if not subscriptions.exists():
        return

    # Get the other user's display name
    other_user = (
        connection.requester if connection.recipient == user else connection.recipient
    )
    display_name = (
        other_user.crushprofile.display_name
        if hasattr(other_user, "crushprofile")
        else other_user.first_name
    )

    # Use context manager for thread-safe language activation
    is_swipe_match = getattr(connection, "flow", "") == "swipe"
    with user_language_context(user):
        if is_swipe_match:
            title = _("It's a match! 🎉")
            body = _("You and %(name)s liked each other at %(event)s. Say hi!") % {
                "name": display_name,
                "event": connection.event.title,
            }
        else:
            title = _("New Connection Request!")
            body = _("%(name)s wants to connect with you!") % {"name": display_name}

    # Use helper for language-prefixed URL. A swipe match opens straight into
    # its chat.
    if is_swipe_match:
        from crush_lu.services.event_swipes import match_chat_route

        url_name, url_kwargs = match_chat_route(connection)
        url = get_user_language_url(user, url_name, kwargs=url_kwargs)
    else:
        url = get_user_language_url(user, "crush_lu:my_connections")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag=f"connection-{connection.id}",
        preference_key="new_connections",
    )


def send_connect_week_request_notification(user, weekly_request):
    """Web push for a received Connect Week request (``user`` is the recipient).

    Names the requester: the inbox the tap opens shows their full profile,
    so the name discloses nothing the click would not.
    """
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_new_connections=True
    )
    if not subscriptions.exists():
        return

    requester = weekly_request.requester
    display_name = (
        requester.crushprofile.display_name
        if hasattr(requester, "crushprofile")
        else requester.first_name
    )

    with user_language_context(user):
        title = _("Someone wants to get to know you")
        body = _(
            "%(name)s chose you after their Connect Week. Take a look and decide."
        ) % {"name": display_name}

    url = get_user_language_url(user, "crush_lu:connect_week_inbox")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag=f"connect-week-request-{weekly_request.id}",
        preference_key="new_connections",
    )


def send_connect_week_request_reminder_notification(user, weekly_request):
    """Web push reminding ``user`` that a received request is still open."""
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_new_connections=True
    )
    if not subscriptions.exists():
        return

    requester = weekly_request.requester
    display_name = (
        requester.crushprofile.display_name
        if hasattr(requester, "crushprofile")
        else requester.first_name
    )

    with user_language_context(user):
        title = _("A request is waiting for your answer")
        body = _(
            "%(name)s chose you and the request closes soon. Take a look and decide."
        ) % {"name": display_name}

    url = get_user_language_url(user, "crush_lu:connect_week_inbox")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        # Same tag as the request's own push: on a device that still shows
        # it, the reminder replaces it instead of stacking a second one.
        tag=f"connect-week-request-{weekly_request.id}",
        preference_key="new_connections",
    )


def send_new_message_notification(user, message):
    """
    Send notification for new connection message.

    Args:
        user: Django User object (recipient)
        message: ConnectionMessage object
    """
    # Check if user wants message notifications
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_new_messages=True
    )
    if not subscriptions.exists():
        return

    sender = message.sender
    display_name = (
        sender.crushprofile.display_name
        if hasattr(sender, "crushprofile")
        else sender.first_name
    )

    # Truncate message for notification
    preview = (
        message.message[:50] + "..." if len(message.message) > 50 else message.message
    )

    # Use context manager for thread-safe language activation
    with user_language_context(user):
        title = _("New message from %(name)s") % {"name": display_name}
        body = preview

    # Use helper for language-prefixed URL
    url = get_user_language_url(
        user,
        "crush_lu:connection_detail",
        kwargs={"connection_id": message.connection.id},
    )

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag=f"message-{message.connection.id}",
        preference_key="new_messages",
    )


def send_profile_approved_notification(user):
    """
    Send notification when profile is approved by coach.

    Args:
        user: Django User object
    """
    # Check if user wants profile update notifications
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_profile_updates=True
    )
    if not subscriptions.exists():
        return

    # Use context manager for thread-safe language activation
    with user_language_context(user):
        title = _("Profile Approved!")
        body = _(
            "Your Crush.lu profile has been approved! You can now register for events."
        )

    # Use helper for language-prefixed URL
    url = get_user_language_url(user, "crush_lu:dashboard")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag="profile-approved",
        preference_key="profile_updates",
    )


def send_profile_revision_notification(user, feedback):
    """
    Send notification when coach requests profile revisions.

    Args:
        user: Django User object
        feedback: Coach feedback text
    """
    # Check if user wants profile update notifications
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_profile_updates=True
    )
    if not subscriptions.exists():
        return

    # Use context manager for thread-safe language activation
    with user_language_context(user):
        title = _("Profile Update Needed")
        body = _("Your Crush Coach has some feedback: %(feedback)s...") % {
            "feedback": feedback[:80]
        }

    # Use helper for language-prefixed URL
    url = get_user_language_url(user, "crush_lu:edit_profile")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag="profile-revision",
        preference_key="profile_updates",
    )


def send_profile_rejected_notification(user, reason):
    """Send notification when a verification is rejected.

    Rides `notify_profile_updates` like the revision and approval pushes: it
    is the same coach-decision channel, and a member who muted those has
    muted this. Without this sender a web-push-only member got no active
    alert at all — only a bell row they would find on their next visit.

    Args:
        user: Django User object
        reason: Why the verification was rejected
    """
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_profile_updates=True
    )
    if not subscriptions.exists():
        return

    with user_language_context(user):
        title = _("Verification Not Approved")
        body = _("%(reason)s") % {"reason": str(reason)[:120]}

    url = get_user_language_url(user, "crush_lu:dashboard")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag="profile-rejected",
        preference_key="profile_updates",
    )


def send_profile_recontact_notification(user):
    """
    Send notification when coach needs user to recontact them.

    Args:
        user: Django User object
    """
    # Check if user wants profile update notifications
    subscriptions = user.push_subscriptions.filter(
        enabled=True, notify_profile_updates=True
    )
    if not subscriptions.exists():
        return

    # Use context manager for thread-safe language activation
    with user_language_context(user):
        title = _("Coach Needs to Speak With You")
        body = _(
            "Your coach tried to reach you. Please contact them to complete your screening call."
        )

    # Use helper for language-prefixed URL
    url = get_user_language_url(user, "crush_lu:profile_submitted")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        tag="profile-recontact",
        preference_key="profile_updates",
    )


def send_test_notification(user):
    """
    Send a test notification to verify push is working.

    Args:
        user: Django User object
    """
    # Use context manager for thread-safe language activation
    with user_language_context(user):
        title = _("Test Notification")
        body = _(
            "Push notifications are working! You'll receive updates about events, messages, and connections."
        )

    # Use helper for language-prefixed URL
    url = get_user_language_url(user, "crush_lu:dashboard")

    return send_push_notification(
        user=user,
        title=title,
        body=body,
        url=url,
        # No preference_key on purpose: "send me a test" means every device
        # the member has enabled, including ones muted for a given category.
        # Answering "did push reach this phone?" is the whole point.
        tag="user-test-notification",
    )
