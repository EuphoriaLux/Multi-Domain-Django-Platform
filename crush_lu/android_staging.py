"""Android staging policy used by the APK handoff, App Links and FCM."""

from .native_staging import ANDROID, enabled as enabled

TESTER_GROUP = ANDROID.tester_group
CALLBACK = ANDROID.callback
HANDOFF_URL = ANDROID.handoff
is_tester = ANDROID.is_tester
denied = ANDROID.denied
remember_coach_sign_in = ANDROID.remember_coach_sign_in
