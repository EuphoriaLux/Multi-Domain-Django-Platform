# Restophone Kiosk (`lu.powerup.restophone`)

Lightweight dedicated Android kiosk launcher for Restophone table tablets (tablet + wired USB-C retro handset). Kept separate from the public `lu.crush.app` Play Store app so it can be sideloaded directly over ADB with full Device Owner Lock Task lockdown, audio-routing, and WebRTC mic privileges.

## Build

Requires Android SDK (`compileSdk 36`, `minSdk 26`, Java 17):

```powershell
.\gradlew.bat assembleDebug
# Output: app\build\outputs\apk\debug\app-debug.apk
```

## Fleet Provisioning (ADB)

Ensure no Google account is signed in on the tablet, then run:

```powershell
.\provision-tablet.ps1 -SetDeviceOwner -TableId "Table 1" -StartUrl "https://power-up.lu/restophone/t/<token>/"
```

This installs the APK, removes OEM bloatware, disables unused background Google apps/radios/animations, activates Device Owner Lock Task Mode (`CATEGORY_HOME` default launcher, blocking Home, Recents, Back, and status bar), and launches directly into the assigned table.

## Staff Escape Hatch & PIN

* **Default Staff PIN:** `2580` (configurable via `-StaffPin` or inside the Staff Menu).
* **On Tablet:** Tap the **top-right corner 5 times within 3 seconds**, enter the Staff PIN, and choose **Actions → Unlock Kiosk & Open Android Settings** (or **Re-Lock Kiosk Mode** when done).
* **Emergency ADB Unlock:**

```powershell
adb shell "am start -n lu.powerup.restophone/.MainActivity --ez lock_task false"
```

## WebView JS Bridge (`window.RestophoneDevice`)

* `startRing()` / `startRingUrl(url)` — plays the bundled loud metallic bell (`R.raw.retro_bell`) using `USAGE_NOTIFICATION_RINGTONE` at max ring volume so it rings out loud on the tablet speaker even while the USB-C handset is plugged in.
* `stopRing()` — stops the active ringtone.
* `setCallActive(active: boolean)` — switches `AudioManager` to `MODE_IN_COMMUNICATION`, requests transient call focus, and pins communication audio to the connected USB/wired handset (API 31+).
* `setScreenBrightness(percent: Int)` — adjusts window brightness (`10`–`100`).
* `getStatusJson()` — returns JSON with `appVersion`, `tableId`, `batteryPct`, `isCharging`, `handsetConnected`, `handsetName`, `isRinging`, `isCallActive`, `isDeviceOwner`, and `startUrl`.
* `openStaffSettings()` — prompts for the Staff PIN and opens the native staff configuration dialog.

## Native Events (`window.onRestophoneEvent(type, payload)`)

* `"handset_changed"` — `{ connected: boolean, name: string }` when the USB-C handset is plugged/unplugged.
* `"handset_button"` — `{ button: "MEDIA_PLAY_PAUSE" | "HEADSETHOOK" | "CALL" | "ENDCALL" | "VOLUME_UP" | "VOLUME_DOWN", keyCode: number, source: string }` when the physical handset button is pressed.
