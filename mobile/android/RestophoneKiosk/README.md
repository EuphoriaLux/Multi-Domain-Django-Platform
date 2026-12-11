# Restophone Kiosk (`lu.powerup.restophone`)

Lightweight dedicated Android kiosk shell for Restophone table tablets (tablet + wired USB-C retro handset). Kept separate from the public `lu.crush.app` Play Store app so it can be sideloaded directly over ADB with full audio-routing, WebRTC mic, and Lock Task kiosk privileges.

## Build

Requires Android SDK (`compileSdk 36`, `minSdk 26`, Java 17):

```powershell
.\gradlew.bat assembleDebug
# Output: app\build\outputs\apk\debug\app-debug.apk
```

## Fleet Provisioning (ADB)

```powershell
.\provision-tablet.ps1 -TableId "Table 1" -StartUrl "https://power-up.lu/atmos/restophone/?table=1"
```

Pass `-SetDeviceOwner` on fresh tablets (before adding any Google accounts) to enable zero-escape Android Lock Task Mode.

## WebView JS Bridge (`window.RestophoneDevice`)

* `startRing()` / `startRingUrl(url)` — plays the bundled loud metallic bell (`R.raw.retro_bell`) using `USAGE_NOTIFICATION_RINGTONE` at max ring volume so it rings out loud on the tablet speaker even while the USB-C handset is plugged in.
* `stopRing()` — stops the active ringtone.
* `setCallActive(active: boolean)` — switches `AudioManager` to `MODE_IN_COMMUNICATION`, requests transient call focus, and pins communication audio to the connected USB/wired handset (API 31+).
* `setScreenBrightness(percent: Int)` — adjusts window brightness (`10`–`100`).
* `getStatusJson()` — returns JSON with `appVersion`, `tableId`, `batteryPct`, `isCharging`, `handsetConnected`, `handsetName`, `isRinging`, `isCallActive`, `isDeviceOwner`, and `startUrl`.
* `openStaffSettings()` — opens the native staff configuration dialog.

## Native Events (`window.onRestophoneEvent(type, payload)`)

* `"handset_changed"` — `{ connected: boolean, name: string }` when the USB-C handset is plugged/unplugged.
* `"handset_button"` — `{ button: "MEDIA_PLAY_PAUSE" | "HEADSETHOOK" | "CALL" | "ENDCALL" | "VOLUME_UP" | "VOLUME_DOWN", keyCode: number, source: string }` when the physical handset button is pressed.

## Hidden Staff Menu

Tap the **top-right corner 5 times within 3 seconds** to edit `Table ID`, `Start URL`, test the loud ring, reload, or exit.
