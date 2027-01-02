#!/bin/bash
# Every sign-in button, in the phone's real Chrome, against a stand-in server.
here=$(dirname "$0"); out=$RUNNER_TEMP/out; mkdir -p "$out"
python3 "$here/server.py" mobile/app/test/fixtures > "$out/server.log" 2> "$out/server.err" &
app=lu.crush.app.local
adb reverse tcp:8000 tcp:8000
adb shell 'echo "chrome --disable-fre --no-default-browser-check --no-first-run" > /data/local/tmp/chrome-command-line'
adb shell am set-debug-app --persistent com.android.chrome
adb shell dumpsys package com.android.chrome | grep -m1 versionName
dump() { adb shell uiautomator dump /sdcard/w.xml > /dev/null 2>&1; adb exec-out cat /sdcard/w.xml > "$out/w.xml"; }
tap() {
  for n in $(seq 10); do
    dump; cp "$out/w.xml" "$out/before.xml"; sleep 1; dump
    cmp -s "$out/before.xml" "$out/w.xml" || [ "$n" -gt 7 ] || continue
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
    sleep 1
  done; echo "   NOT FOUND: $1"; texts; return 1
}
texts() { dump; echo "   screen: $(grep -oE '(text|content-desc)="[^"]+"' "$out/w.xml" | sort -u | cut -c1-90 | head -16 | tr '\n' ' ')"; }
top() { adb shell dumpsys activity activities | tr -d '\r' | grep -m1 -E "topResumedActivity|mResumedActivity" | grep -oE "[a-z.]+/[A-Za-z0-9_.]+"; }
adb install -g "$RUNNER_TEMP/app.apk" > /dev/null
for way in LuxID Apple Facebook Google Microsoft email; do
  echo "=== $way"
  adb shell pm clear $app > /dev/null; : > "$out/server.log"; adb logcat -c
  adb shell am start -W -n $app/lu.crush.app.MainActivity > /dev/null; sleep 4
  [ $way = LuxID ] && texts
  [ $way = email ] && { adb shell input swipe 150 500 150 100 300; sleep 1; }
  tap "Continue with $way"; sleep 4
  case $way in
    LuxID|Apple) tap "Yes that is me" ;;
    Facebook) tap "Yes that is me"; sleep 2; echo "   top: $(top)"; tap "Go back to the app" ;;
  esac
  sleep 4; echo "   top: $(top)"; texts
  tr -d '\000' < "$out/server.log" | sed 's/^/     /'
  adb logcat -d | grep -E "FATAL" | head -3
  [ $way = email ] && { adb shell input keyevent BACK; sleep 2; echo "   after back: $(top)"; texts; }
done
echo "=== another website opens the address"
: > "$out/server.log"
adb shell am start -a android.intent.action.VIEW -d http://127.0.0.1:8000/other com.android.chrome > /dev/null; sleep 4
grep -q "No thanks" "$out/w.xml" || dump; grep -q "No thanks" "$out/w.xml" && tap "No thanks"; sleep 2; tap "Win a prize"; sleep 3; sed 's/^/     /' "$out/server.log"
exit 0
