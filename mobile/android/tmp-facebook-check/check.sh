#!/bin/bash
# The app, a stand-in for the Facebook app, and a tap on "Continue with Facebook".
here=$(dirname "$0"); out=$RUNNER_TEMP/out; mkdir -p "$out"; kind=$1
echo known > "$out/answer"
python3 "$here/server.py" mobile/app/test/fixtures "$out/answer" > "$out/server.log" 2>"$out/server.err" &
app=lu.crush.app.local
see() { adb exec-out screencap -p > "$out/$1.png"; }
tap() { # text, waits up to 40 s
  for _ in $(seq 20); do
    adb shell uiautomator dump /sdcard/w.xml > /dev/null 2>&1; adb exec-out cat /sdcard/w.xml > "$out/w.xml"
    b=$(python3 - "$out/w.xml" "$1" <<'P'
import re,sys
t=open(sys.argv[1],encoding="utf8",errors="replace").read()
for n in re.findall(r"<node [^>]*>",t):
    if sys.argv[2].lower() in n.lower():
        m=re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"',n)
        if m: a=list(map(int,m.groups())); print((a[0]+a[2])//2,(a[1]+a[3])//2)
P
    ); b=$(echo "$b" | tail -1)
    [ -n "$b" ] && { adb shell input tap $b; echo "   tapped: $1"; return 0; }
    sleep 2
  done; echo "   NOT FOUND: $1"; grep -oE '(text|content-desc)="[^"]+"' "$out/w.xml" | sort -u | head -20; return 1
}
top() { adb shell dumpsys activity activities | tr -d '\r' | grep -m1 -E "topResumedActivity|mResumedActivity" | grep -oE "[a-z.]+/[A-Za-z0-9_.]+"; }
start() { adb shell pm clear $app > /dev/null; adb logcat -c; : > "$out/server.log"; adb shell am start -W -n $app/lu.crush.app.MainActivity > /dev/null; sleep 6; }
report() { echo "   top: $(top)"; echo "   server:"; tr -d '\000' < "$out/server.log" | cut -c1-200 | sed 's/^/     /'; texts; adb logcat -d | grep -E "STANDIN|FATAL|com.facebook.(Graph|internal|login)" | cut -c1-330 | head -25; }
texts() { adb shell uiautomator dump /sdcard/w.xml > /dev/null 2>&1; echo "   screen: $(adb exec-out cat /sdcard/w.xml | grep -oE '(text|content-desc)="[^"]+"' | sort -u | cut -c1-120 | head -14 | tr '\n' ' ')"; }
adb install -g "$RUNNER_TEMP/app.apk"
echo "=== without the Facebook app"; start; see 1-without; adb shell uiautomator dump /sdcard/w.xml >/dev/null; sleep 2; adb shell uiautomator dump /sdcard/w.xml > /dev/null; adb exec-out cat /sdcard/w.xml | grep -oE '(text|content-desc)="[^"]+"' | sort -u; echo "   before any tap, Facebook's library said:"; adb logcat -d | grep -ciE "FacebookSdk|com.facebook"
adb install -g "$RUNNER_TEMP/standin.apk"
echo "=== with it: a member"; start; see 2-button; tap "Continue with Facebook"; sleep 5; see 3-facebook; echo "   top: $(top)"
if [ "$kind" = debug ]; then
  tap "Continue as Lea"; sleep 6; see 4-signed-in; report
  echo "   kept on the phone:"; adb shell run-as $app ls shared_prefs; adb shell run-as $app grep -rc "stand-in-token" shared_prefs
  adb shell run-as $app cat shared_prefs/com.facebook.AccessTokenManager.SharedPreferences.xml
  echo "=== the Facebook app answers with a code"; start; tap "Continue with Facebook"; sleep 4; tap "Answer with a code"; sleep 8; report
  echo "=== somebody new"; echo new > "$out/answer"; start; tap "Continue with Facebook"; sleep 4; tap "Continue as Lea"; sleep 5; see 5-new; report; tap "Open browser"; sleep 6; see 6-browser; report
  echo "=== changed their mind"; start; tap "Continue with Facebook"; sleep 4; adb shell input keyevent BACK; sleep 4; see 7-back; report
else
  sleep 8; see 4-release; report
fi
exit 0
