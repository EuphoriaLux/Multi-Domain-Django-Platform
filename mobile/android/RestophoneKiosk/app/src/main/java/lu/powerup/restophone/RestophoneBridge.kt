package lu.powerup.restophone

import android.app.admin.DevicePolicyManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Handler
import android.os.Looper
import android.webkit.JavascriptInterface
import org.json.JSONObject

class RestophoneBridge(
    private val activity: MainActivity,
    private val prefs: KioskPrefs,
    private val audioController: RestophoneAudioController
) {
    private val mainHandler = Handler(Looper.getMainLooper())

    @JavascriptInterface
    fun startRing() {
        mainHandler.post { audioController.startRing(null) }
    }

    @JavascriptInterface
    fun startRingUrl(url: String?) {
        mainHandler.post { audioController.startRing(url) }
    }

    @JavascriptInterface
    fun stopRing() {
        mainHandler.post { audioController.stopRing() }
    }

    @JavascriptInterface
    fun setCallActive(active: Boolean) {
        mainHandler.post { audioController.setCallActive(active) }
    }

    @JavascriptInterface
    fun setScreenBrightness(percent: Int) {
        val clamped = percent.coerceIn(10, 100)
        mainHandler.post {
            val lp = activity.window.attributes
            lp.screenBrightness = clamped / 100f
            activity.window.attributes = lp
        }
    }

    @JavascriptInterface
    fun getStatusJson(): String {
        val batteryIntent = activity.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = batteryIntent?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = batteryIntent?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        val batteryPct = if (level >= 0 && scale > 0) (level * 100) / scale else -1
        val status = batteryIntent?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        val isCharging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
            status == BatteryManager.BATTERY_STATUS_FULL

        val dpm = activity.getSystemService(Context.DEVICE_POLICY_SERVICE) as DevicePolicyManager
        val isDeviceOwner = dpm.isDeviceOwnerApp(activity.packageName)

        return JSONObject().apply {
            put("appVersion", BuildConfig.VERSION_NAME)
            put("tableId", prefs.tableId)
            put("batteryPct", batteryPct)
            put("isCharging", isCharging)
            put("handsetConnected", audioController.isHandsetConnected())
            put("handsetName", audioController.getHandsetName())
            put("isRinging", audioController.isRinging)
            put("isCallActive", audioController.isCallActive)
            put("isDeviceOwner", isDeviceOwner)
            put("startUrl", prefs.startUrl)
        }.toString()
    }

    @JavascriptInterface
    fun openStaffSettings() {
        mainHandler.post { activity.promptStaffPinThenOpenMenu() }
    }
}
