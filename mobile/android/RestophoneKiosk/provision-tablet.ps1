<#
.SYNOPSIS
    Provisions and optimizes an Android tablet over ADB for Restophone Kiosk mode.
.EXAMPLE
    .\provision-tablet.ps1 -SetDeviceOwner -TableId "Table 1" -StartUrl "https://power-up.lu/restophone/t/<token>/"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$TableId,

    [Parameter(Mandatory = $true)]
    [string]$StartUrl,

    [string]$StaffPin = "2580",

    [string]$Serial = "",

    [string]$ApkPath = "",

    [switch]$SetDeviceOwner,

    [switch]$SkipOptimize
)

$ErrorActionPreference = "Stop"
$PackageName = "lu.powerup.restophone"
$AdminReceiver = "$PackageName/.KioskDeviceAdminReceiver"

if (-not $ApkPath) {
    $ApkPath = Join-Path $PSScriptRoot "app\build\outputs\apk\debug\app-debug.apk"
}
if (-not (Test-Path $ApkPath)) {
    throw "APK not found at '$ApkPath'. Build first with .\gradlew.bat assembleDebug"
}

$adbCmd = Get-Command adb -ErrorAction SilentlyContinue
if ($adbCmd) {
    $adb = $adbCmd.Source
} elseif (Test-Path "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe") {
    $adb = "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe"
} else {
    throw "adb.exe not found on PATH or in %LOCALAPPDATA%\Android\Sdk\platform-tools"
}

& $adb start-server | Out-Null

if (-not $Serial) {
    $lines = & $adb devices
    $Serial = ($lines | Select-String "^(\S+)\s+device\s*$" | ForEach-Object { $_.Matches.Groups[1].Value } | Select-Object -First 1)
}
if (-not $Serial) {
    throw "No online ADB device found. Connect via USB or Wireless ADB and pass -Serial if multiple devices are attached."
}

Write-Host "Provisioning '$TableId' on device '$Serial'..."

# 1. Install APK and grant permissions / Doze whitelist
& $adb -s $Serial install -r $ApkPath
if ($LASTEXITCODE -ne 0) { throw "adb install failed" }

& $adb -s $Serial shell "pm grant $PackageName android.permission.RECORD_AUDIO"
& $adb -s $Serial shell "dumpsys deviceidle whitelist +$PackageName"
& $adb -s $Serial shell "appops set $PackageName RUN_ANY_IN_BACKGROUND allow"

# 2. Apply restaurant-kiosk OS settings (rotation left unlocked per venue preference)
& $adb -s $Serial shell "settings put global stay_on_while_plugged_in 7"
& $adb -s $Serial shell "settings put system screen_off_timeout 1800000"
& $adb -s $Serial shell "settings put system screen_brightness_mode 0"
& $adb -s $Serial shell "settings put system screen_brightness 140"
& $adb -s $Serial shell "settings put secure ui_night_mode 2"
& $adb -s $Serial shell "settings put system sound_effects_enabled 0"
& $adb -s $Serial shell "settings put system haptic_feedback_enabled 0"
& $adb -s $Serial shell "settings put system dtmf_tone 0"
& $adb -s $Serial shell "settings put global charging_sounds_enabled 0"
& $adb -s $Serial shell "settings put system lockscreen_sounds_enabled 0"
& $adb -s $Serial shell "cmd media_session volume --stream 5 --set 0 >/dev/null 2>&1 || true"
& $adb -s $Serial shell "cmd media_session volume --stream 1 --set 0 >/dev/null 2>&1 || true"
& $adb -s $Serial shell "settings put global heads_up_notifications_enabled 0"
& $adb -s $Serial shell "settings put secure screensaver_enabled 0"
& $adb -s $Serial shell "settings put secure accessibility_shortcut_enabled 0"
& $adb -s $Serial shell "settings put global wifi_sleep_policy 2"
& $adb -s $Serial shell "settings put global wifi_scan_always_enabled 0"
& $adb -s $Serial shell "settings put global ble_scan_always_enabled 0"
& $adb -s $Serial shell "settings put global wifi_suspend_optimizations_enabled 0"
& $adb -s $Serial shell "settings put global app_standby_enabled 0"
& $adb -s $Serial shell "settings put global adaptive_battery_management_enabled 0"
# Use gesture navigation so bottom-up swipes in Lock Task Mode do not reveal a Back button
& $adb -s $Serial shell "cmd overlay enable com.android.internal.systemui.navbar.gestural >/dev/null 2>&1 || true"

# 3. Optional debloat + radio/animation optimization (reversible via pm enable)
if (-not $SkipOptimize) {
    Write-Host "Optimizing tablet (removing OEM bloat, disabling unused background apps, tuning radios/animations)..."

    $installedThirdParty = & $adb -s $Serial shell "pm list packages -3"
    $bloatThirdParty = @(
        "com.aeezo.ai.magicscreen",
        "com.efercro.os.kids",
        "com.ludigames.ms.fullPortal",
        "de.ozerov.fully"
    )
    foreach ($pkg in $bloatThirdParty) {
        if ($installedThirdParty -match ("package:" + [regex]::Escape($pkg) + "\b")) {
            Write-Host "  Uninstalling $pkg..."
            & $adb -s $Serial uninstall $pkg | Out-Null
        }
    }

    $enabledPkgs = & $adb -s $Serial shell "pm list packages -e"
    $disablePkgs = @(
        "com.google.android.apps.searchlite",
        "com.google.android.calendar",
        "com.android.providers.calendar",
        "com.google.android.apps.wellbeing",
        "com.google.android.youtube",
        "com.google.android.apps.youtube.music",
        "com.google.android.gm",
        "com.google.android.apps.maps",
        "com.google.android.videos",
        "com.google.android.apps.docs",
        "com.google.android.apps.photosgo",
        "com.google.android.apps.tachyon",
        "com.google.android.apps.assistant",
        "com.google.android.apps.messaging",
        "com.google.android.printservice.recommendation",
        "com.android.printspooler",
        "com.yhk.qeota"
    )
    foreach ($pkg in $disablePkgs) {
        if ($enabledPkgs -match ("package:" + [regex]::Escape($pkg) + "\b")) {
            Write-Host "  Disabling $pkg..."
            & $adb -s $Serial shell "pm disable-user --user 0 $pkg" | Out-Null
        }
    }

    # Disable unused radios (Bluetooth + GPS) & set animations to 0
    & $adb -s $Serial shell "cmd bluetooth_manager disable >/dev/null 2>&1 || true; settings put global bluetooth_on 0; settings put secure location_mode 0"
    & $adb -s $Serial shell "settings put global window_animation_scale 0; settings put global transition_animation_scale 0; settings put global animator_duration_scale 0"
}

# 4. Optional zero-escape Device Owner Lock Task Mode (requires no active accounts on tablet)
if ($SetDeviceOwner) {
    $owners = & $adb -s $Serial shell "dpm list-owners"
    if ($owners -match [regex]::Escape($AdminReceiver)) {
        Write-Host "Device Owner already active ($AdminReceiver)."
    } else {
        Write-Host "Setting Device Owner for Lock Task Mode..."
        & $adb -s $Serial shell "dpm set-device-owner $AdminReceiver"
        if ($LASTEXITCODE -ne 0) { throw "dpm set-device-owner failed (remove existing Google accounts first)" }
    }
}

# 5. Launch app with Table ID, Start URL, Staff PIN, and Lock Task enabled
$safeUrl = $StartUrl.Replace("'", "")
$safeTable = $TableId.Replace("'", "")
$safePin = $StaffPin.Replace("'", "")
& $adb -s $Serial shell "am start -n $PackageName/.MainActivity --es url '$safeUrl' --es table_id '$safeTable' --es staff_pin '$safePin' --ez lock_task true"
if ($LASTEXITCODE -ne 0) { throw "Failed to launch MainActivity" }

Write-Host "Provisioned '$TableId' -> $StartUrl"
