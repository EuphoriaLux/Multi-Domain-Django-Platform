<#
.SYNOPSIS
    Provisions an Android tablet over ADB for Restophone Kiosk mode.
.EXAMPLE
    .\provision-tablet.ps1 -TableId "Table 1" -StartUrl "https://power-up.lu/atmos/restophone/?table=1"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$TableId,

    [Parameter(Mandatory = $true)]
    [string]$StartUrl,

    [string]$Serial = "",

    [string]$ApkPath = "",

    [switch]$SetDeviceOwner
)

$ErrorActionPreference = "Stop"
$PackageName = "lu.powerup.restophone"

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
    $Serial = ($lines | Select-String "^(\S+)\s+device$" | ForEach-Object { $_.Matches.Groups[1].Value } | Select-Object -First 1)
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

# 2. Apply restaurant-kiosk OS settings
& $adb -s $Serial shell "settings put global stay_on_while_plugged_in 7"
& $adb -s $Serial shell "settings put system screen_off_timeout 1800000"
& $adb -s $Serial shell "settings put system screen_brightness_mode 0"
& $adb -s $Serial shell "settings put system screen_brightness 140"
& $adb -s $Serial shell "settings put secure ui_night_mode 2"
& $adb -s $Serial shell "settings put system sound_effects_enabled 0"
& $adb -s $Serial shell "settings put global wifi_sleep_policy 2"
& $adb -s $Serial shell "settings put global adaptive_battery_management_enabled 0"

# 3. Optional zero-escape Device Owner Lock Task Mode (requires no active accounts on tablet)
if ($SetDeviceOwner) {
    Write-Host "Setting Device Owner for Lock Task Mode..."
    & $adb -s $Serial shell "dpm set-device-owner $PackageName/.KioskDeviceAdminReceiver"
    if ($LASTEXITCODE -ne 0) { throw "dpm set-device-owner failed (remove existing Google accounts first)" }
}

# 4. Launch app with Table ID and Start URL
& $adb -s $Serial shell am start -n "$PackageName/.MainActivity" --es url "$StartUrl" --es table_id "$TableId"
if ($LASTEXITCODE -ne 0) { throw "Failed to launch MainActivity" }

Write-Host "Provisioned '$TableId' -> $StartUrl"
