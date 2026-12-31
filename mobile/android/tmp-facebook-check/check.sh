#!/bin/bash
# Which app Android shows for a provider whose address another app claims.
here=$(dirname "$0"); out=$RUNNER_TEMP/out; mkdir -p "$out"
adb root; sleep 5; adb wait-for-device
adb reverse tcp:8001 tcp:8001
adb install -g "$RUNNER_TEMP/standin.apk"
adb shell pm set-app-links --package test.standin STATE_APPROVED all
adb shell pm set-app-links-user-selection --user 0 --package test.standin true all
adb shell pm get-app-links --user 0 test.standin
adb shell dumpsys package com.android.chrome | grep -m1 versionName
adb shell "echo 'chrome --disable-fre --no-first-run --no-default-browser-check' > /data/local/tmp/chrome-command-line"
adb shell am set-debug-app --persistent com.android.chrome
adb shell pm grant com.android.chrome android.permission.POST_NOTIFICATIONS
python3 "$here/server.py" > "$out/server.log" 2>/dev/null &
size=$(adb shell wm size | tr -d '\r' | sed 's/.* //'); x=$((${size%x*} / 2)); y=$((${size#*x} / 2))
wait_for() { for _ in $(seq 20); do tail -n +"$from" "$out/server.log" | grep -q "$1" && return 0; sleep 1; done; return 1; }
run() { # tab|custom variant target
  local extra=""; [ "$1" = custom ] && extra="--esn android.support.customtabs.extra.SESSION"
  adb shell am force-stop com.android.chrome; adb shell am force-stop test.standin; adb shell input keyevent HOME
  from=$(($(wc -l < "$out/server.log") + 1))
  adb shell "am start -W -a android.intent.action.VIEW -p com.android.chrome $extra -d 'http://10.0.2.2:8000/start?v=$2&t=$3'" > /dev/null
  wait_for "GET 10.0.2.2:8000 /start" || echo "      page not opened"
  sleep 3; adb logcat -c; adb shell input tap $x $y
  if [ "$3" = facebook ]; then sleep 9
  elif [ "$3" = auto ]; then sleep 6
  else wait_for /m-dialog && { sleep 3; adb shell input tap $x $y; }; sleep 6; fi
  top() { adb shell dumpsys activity activities | tr -d '\r' | grep -m1 -E "topResumedActivity|mResumedActivity" | grep -oE "[a-z.]+/[A-Za-z0-9_.]+"; }
  local note="by itself"
  adb exec-out screencap -p > "$out/$1-$2-$3.png"
  if [ "$3" != facebook ] && [[ $(top) == com.android.chrome/* ]]; then
    note="after a tap on the button"; adb shell input tap $x $y; sleep 4
  fi
  local opened now
  now=$(top)
  opened=$(adb logcat -d | tr -d '\r' | grep "START u0" | grep -oE "dat=[^ ]+|cmp=[^ }]+" | paste -sd' ')
  printf '%-7s %-14s %-9s top=%s (%s)\n' "$1" "$2" "$3" "$now" "$note"
  echo "      opened: $opened"
  echo "      server: $(tail -n +"$from" "$out/server.log" | awk '{print $1, $2, $3}' | sed 's/10.0.2.2:8000/crush/; s/\?.*//' | paste -sd'>')"
}
for tab in custom tab; do
  for v in plain redirect-ours redirect-installed; do
    for t in facebook consent auto hop; do run $tab $v $t; done
  done
done
adb shell pm set-app-links-allowed --user 0 --package test.standin false
echo "=== with 'Open supported links' turned off"
run custom plain facebook; run custom plain consent
exit 0
