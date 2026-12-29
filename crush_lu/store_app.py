"""The app in the phone's store, which the website offers instead of the web app.

Tom, 2026-12-29: nobody should install the web app any more, and people who
have it should move to the store app. Their web app keeps working meanwhile.
"""

import re

from django.conf import settings

from .ios_app_utils import (
    is_android_device,
    is_app_login_sheet,
    is_ios_device,
    is_native_app_request,
)

# Always the public app: the staging apps are not in a store.
PLAY_STORE_URL = "https://play.google.com/store/apps/details?id=lu.crush.app"


def store_app_url(request):
    """Where this phone gets the app; "" where there is nothing to offer.

    A computer has no store with our app. An iPhone gets nothing until Apple has
    approved the app and ``IOS_APP_STORE_URL`` is set.
    """
    if is_native_app_request(request) or is_app_login_sheet(request):
        return ""
    if is_ios_device(request):
        return settings.IOS_APP_STORE_URL
    return PLAY_STORE_URL if is_android_device(request) else ""


def ios_app_store_id(request):
    """The number that Safari's own app offer needs, or ""."""
    if is_native_app_request(request) or is_app_login_sheet(request):
        return ""
    found = re.search(r"/id(\d+)", settings.IOS_APP_STORE_URL)
    return found[1] if found else ""


def has_store_app(request):
    """Has the app on a phone like this one sent us its address for alerts?"""
    devices = (
        request.user.ios_app_devices
        if is_ios_device(request)
        else request.user.android_app_devices
    )
    return devices.filter(enabled=True).exists()
