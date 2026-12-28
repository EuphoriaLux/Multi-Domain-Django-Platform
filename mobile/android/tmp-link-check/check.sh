#!/bin/bash
# What Android itself does with crush.lu links. Nothing is sent to crush.lu:
# the addresses are only resolved, never opened.
api=$1
apk=$RUNNER_TEMP/apk
failed=0
adb root; sleep 5; adb wait-for-device

resolve() {
  adb shell "cmd package resolve-activity --brief -a android.intent.action.VIEW \
    -c android.intent.category.BROWSABLE -c android.intent.category.DEFAULT \
    -d 'https://crush.lu$1'" | tr -d '\r' | tail -1
}

expect() { # app|browser path
  local found where
  found=$(resolve "$2")
  case $found in lu.crush.app/*) where=app ;; *) where=browser ;; esac
  if [ "$where" = "$1" ]; then echo "ok    $2 -> $found"
  else echo "WRONG $2 -> $found (expected $1)"; failed=1; fi
}

approve() { # what a verified Play Store build has
  if [ "$api" -ge 31 ]; then
    adb shell pm set-app-links --package lu.crush.app STATE_APPROVED crush.lu
    adb shell pm get-app-links lu.crush.app
  else
    adb shell pm set-app-link --user 0 lu.crush.app always
    adb shell pm get-app-link --user 0 lu.crush.app
  fi
}

callback='/accounts/google/login/callback/?state=x&code=y'
echo "=== the app as it is on main"
adb install -g "$apk/before.apk"; approve
expect app "$callback"
expect app /en/dashboard/
adb uninstall lu.crush.app

echo "=== the app of this branch"
adb install -g "$apk/after.apk"; approve
for path in "$callback" /accounts/luxid/login/callback/?state=x /accounts/login/ \
  /en/login/ /fr/signup/ /en/oauth/landing/ /api/mobile/android/auth/handoff/ \
  /accounts/apple/login/callback/finish/; do
  expect browser "$path"
done
for path in / /en/ /en/dashboard/ /de/events/36/ /events/36/ /fr/coach/events/36/ \
  /en/crush-connect/ /payments/mollie/return/ /c/token/ /accounts/confirm-email/key/ \
  /accounts/password/reset/key/1-abc/; do
  expect app "$path"
done
echo "=== while an account is being linked"
adb shell pm enable lu.crush.app/lu.crush.app.AccountLinkReturn
expect app /accounts/luxid/login/callback/?state=x
expect browser /en/login/
adb shell pm default-state lu.crush.app/lu.crush.app.AccountLinkReturn
expect browser /accounts/luxid/login/callback/?state=x
adb uninstall lu.crush.app

echo "=== linking, with a server on this machine"
log=$RUNNER_TEMP/server.log
python3 mobile/android/tmp-link-check/server.py > "$log" 2>&1 &
server=$!
claimed() {
  adb shell dumpsys package lu.crush.app.local | tr -d '\r' |
    sed -n '/enabledComponents:/,/^ *[A-Za-z ]*:/p' | grep -q AccountLinkReturn
}
is() { # what, command
  if "${@:2}"; then echo "ok    $1"; else echo "WRONG $1"; failed=1; fi
}
isnot() { if "${@:2}"; then echo "WRONG $1"; failed=1; else echo "ok    $1"; fi; }
adb install -g "$apk/local.apk"
adb shell am start -W -n lu.crush.app.local/lu.crush.app.MainActivity
for _ in $(seq 60); do claimed && break; sleep 1; done
is "the return address is claimed once the link started" claimed
adb shell "am start -W -a android.intent.action.VIEW -c android.intent.category.BROWSABLE \
  -n lu.crush.app.local/lu.crush.app.AccountLinkReturn \
  -d 'http://10.0.2.2:8000/accounts/luxid/login/callback/?state=s1&code=c1'"
for _ in $(seq 60); do grep -q "/en/linked/" "$log" && break; sleep 1; done
cat "$log"
is "the callback reached the page that began, with its session" \
  grep -q "GET /accounts/luxid/login/callback/.*app=True cookie=.*sid=webview" "$log"
isnot "the return address is given back afterwards" claimed

echo "=== a link given up halfway"
adb shell am force-stop lu.crush.app.local
adb shell pm enable lu.crush.app.local/lu.crush.app.AccountLinkReturn
is "(claimed)" claimed
kill $server # so that the page does not start another link
adb shell am start -W -n lu.crush.app.local/lu.crush.app.MainActivity
sleep 5
isnot "opening the app again gives the return address back" claimed
adb logcat -d | grep -A15 "FATAL EXCEPTION" && failed=1
exit $failed
