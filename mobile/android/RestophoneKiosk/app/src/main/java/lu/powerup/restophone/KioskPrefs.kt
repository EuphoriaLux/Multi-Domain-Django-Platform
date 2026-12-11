package lu.powerup.restophone

import android.content.Context

class KioskPrefs(context: Context) {
    private val prefs = context.getSharedPreferences("restophone_kiosk", Context.MODE_PRIVATE)

    var startUrl: String
        get() = prefs.getString(KEY_START_URL, DEFAULT_START_URL) ?: DEFAULT_START_URL
        set(value) = prefs.edit().putString(KEY_START_URL, value.trim().ifEmpty { DEFAULT_START_URL }).apply()

    var tableId: String
        get() = prefs.getString(KEY_TABLE_ID, DEFAULT_TABLE_ID) ?: DEFAULT_TABLE_ID
        set(value) = prefs.edit().putString(KEY_TABLE_ID, value.trim().ifEmpty { DEFAULT_TABLE_ID }).apply()

    var staffPin: String
        get() = prefs.getString(KEY_STAFF_PIN, DEFAULT_STAFF_PIN) ?: DEFAULT_STAFF_PIN
        set(value) = prefs.edit().putString(KEY_STAFF_PIN, value.trim().ifEmpty { DEFAULT_STAFF_PIN }).apply()

    var autoStartOnBoot: Boolean
        get() = prefs.getBoolean(KEY_AUTO_START_ON_BOOT, true)
        set(value) = prefs.edit().putBoolean(KEY_AUTO_START_ON_BOOT, value).apply()

    var lockTaskEnabled: Boolean
        get() = prefs.getBoolean(KEY_LOCK_TASK_ENABLED, true)
        set(value) = prefs.edit().putBoolean(KEY_LOCK_TASK_ENABLED, value).apply()

    companion object {
        const val DEFAULT_START_URL = "http://localhost:8765/"
        const val DEFAULT_TABLE_ID = "Table 1"
        const val DEFAULT_STAFF_PIN = "2580"
        private const val KEY_START_URL = "start_url"
        private const val KEY_TABLE_ID = "table_id"
        private const val KEY_STAFF_PIN = "staff_pin"
        private const val KEY_AUTO_START_ON_BOOT = "auto_start_on_boot"
        private const val KEY_LOCK_TASK_ENABLED = "lock_task_enabled"
    }
}
