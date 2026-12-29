import base64
import binascii
import logging
import time

import httpx
import jwt
from django.conf import settings

from . import native_staging
from .ios_app_utils import MEMBER_APP_TOKEN
from .models import IOSAppDevice

logger = logging.getLogger(__name__)

APNS_PRODUCTION_HOST = "https://api.push.apple.com"
APNS_SANDBOX_HOST = "https://api.sandbox.push.apple.com"


def _topic():
    if native_staging.enabled():
        return native_staging.IOS_BUNDLE_ID, "production"
    return settings.IOS_APNS_BUNDLE_ID, (
        "sandbox" if settings.IOS_APNS_USE_SANDBOX else "production"
    )


def _get_apns_config():
    bundle_id, environment = _topic()
    if native_staging.enabled():
        # TestFlight signs for production APNs, independently of any old
        # sandbox setting or previous App Store key present on the slot.
        key_id = settings.IOS_TESTFLIGHT_APNS_KEY_ID
        private_key = ""
        private_key_base64 = settings.IOS_TESTFLIGHT_APNS_PRIVATE_KEY_BASE64
    else:
        key_id = settings.IOS_APNS_KEY_ID
        private_key = settings.IOS_APNS_PRIVATE_KEY
        private_key_base64 = settings.IOS_APNS_PRIVATE_KEY_BASE64
    if not private_key and private_key_base64:
        try:
            private_key = base64.b64decode(private_key_base64).decode("utf-8")
        except (binascii.Error, ValueError):
            return None

    team_id = settings.IOS_APNS_TEAM_ID

    if not all([key_id, team_id, bundle_id, private_key]):
        return None

    return {
        "key_id": key_id,
        "team_id": team_id,
        "bundle_id": bundle_id,
        "private_key": private_key,
        "host": APNS_SANDBOX_HOST if environment == "sandbox" else APNS_PRODUCTION_HOST,
    }


def eligible_devices(user_id):
    """Keep App Store, development and staging TestFlight registrations apart."""
    bundle_id, environment = _topic()
    devices = IOSAppDevice.objects.filter(
        user_id=user_id, enabled=True, bundle_id=bundle_id, environment=environment
    )
    if native_staging.enabled():
        return devices.filter(
            user__is_active=True,
            user__groups__name=native_staging.IOS.tester_group,
        )
    return devices.exclude(bundle_id=native_staging.IOS_BUNDLE_ID)


def _build_apns_jwt(config):
    return jwt.encode(
        {"iss": config["team_id"], "iat": int(time.time())},
        config["private_key"],
        algorithm="ES256",
        headers={"kid": config["key_id"]},
    )


def send_ios_push_to_device(
    device, title, body, url="/en/dashboard/", tag="crush-ios", *, replace=False
):
    """``replace``: take the place of an earlier alert with the same ``tag``."""
    # A registration may since have been disabled or moved to another user.
    # Check again here so a direct single-device send has the same safeguards.
    if (
        not eligible_devices(device.user_id)
        .filter(pk=device.pk, device_token=device.device_token)
        .exists()
    ):
        return False
    config = _get_apns_config()
    if not config:
        logger.warning("iOS app APNS settings are not configured.")
        return False

    token = _build_apns_jwt(config)
    headers = {
        "authorization": f"bearer {token}",
        "apns-topic": config["bundle_id"],
        "apns-push-type": "alert",
        "apns-priority": "10",
    }
    if replace:
        headers["apns-collapse-id"] = tag[:64]
    payload = {
        "aps": {
            "alert": {
                "title": str(title or "Crush.lu")[:120],
                "body": str(body or "")[:240],
            },
            "sound": "default",
        },
        "url": url or "/en/dashboard/",
        "tag": tag,
    }

    request_url = f"{config['host']}/3/device/{device.device_token}"
    try:
        with httpx.Client(http2=True, timeout=10.0) as client:
            response = client.post(request_url, headers=headers, json=payload)
    except Exception as exc:
        # An HTTP exception may include the APNs device token in its URL.
        logger.warning(
            "APNS request failed for iOS device %s: %s", device.id, type(exc).__name__
        )
        device.mark_failure()
        return False

    if response.status_code == 200:
        device.mark_success()
        return True

    if response.status_code == 410:
        device.enabled = False
        device.failure_count += 1
        device.save(update_fields=["enabled", "failure_count"])
        logger.info("Disabled expired iOS APNS token for device %s", device.id)
    else:
        device.mark_failure()
        logger.warning(
            "APNS app push failed (%s) for iOS device %s",
            response.status_code,
            device.id,
        )
    return False


def send_native_push_notification(
    user,
    title,
    body,
    url="/en/dashboard/",
    tag="crush-ios",
    preference_key=None,
    member_app_only=False,
):
    """``member_app_only``: leave out the App Store app (``member_app_push``)."""
    devices = eligible_devices(user.pk)
    if member_app_only:
        devices = devices.filter(user_agent__contains=MEMBER_APP_TOKEN)
    if preference_key:
        devices = devices.filter(**{f"notify_{preference_key}": True})

    total = devices.count()
    if not total:
        return {"success": 0, "failed": 0, "total": 0}

    if not _get_apns_config():
        logger.warning(
            "Skipping iOS push for user ID %s: APNS settings are missing.", user.id
        )
        return {"success": 0, "failed": 0, "total": total}

    # Bounded like the web fan-out in push_notifications.send_push_notification:
    # production has no task worker, so this loop runs inside the request that
    # triggered the notification. Each APNs call can hang for its timeout, so
    # the deadline — not the count — is what keeps a member with a pile of
    # stale devices from eating the gunicorn window.
    limit = getattr(settings, "CRUSH_PUSH_FANOUT_LIMIT", 10)
    budget = getattr(settings, "CRUSH_PUSH_FANOUT_BUDGET_SECONDS", 10.0)
    deadline = time.monotonic() + budget

    success_count = 0
    failed_count = 0
    attempted = 0
    for device in devices[:limit]:
        if time.monotonic() >= deadline:
            break
        attempted += 1
        if send_ios_push_to_device(
            device, title, body, url=url, tag=tag, replace=member_app_only
        ):
            success_count += 1
        else:
            failed_count += 1

    skipped = total - attempted
    if skipped > 0:
        logger.warning(
            "iOS push fan-out for user ID %s bounded: sent to %s of %s "
            "device(s), %s skipped (limit=%s, budget=%ss)",
            user.id,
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
