package lu.powerup.restophone

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.app.admin.DevicePolicyManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    private lateinit var prefs: KioskPrefs
    private lateinit var webView: WebView
    private lateinit var audioController: RestophoneAudioController
    private lateinit var bridge: RestophoneBridge
    private var mediaSession: MediaSession? = null

    private var cornerTapCount = 0
    private var firstCornerTapAt = 0L
    private var lastButtonKeyCode = -1
    private var lastButtonTime = 0L

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(R.layout.activity_main)
        applyImmersiveMode()

        prefs = KioskPrefs(this)
        applyLaunchIntentExtras(intent)

        audioController = RestophoneAudioController(this) { connected, name ->
            val payload = JSONObject().apply {
                put("connected", connected)
                put("name", name)
            }
            dispatchJsEvent("handset_changed", payload)
        }

        webView = findViewById(R.id.kioskWebView)
        bridge = RestophoneBridge(this, prefs, audioController)
        configureWebView()
        setupMediaSession()
        setupCornerMenu()
        ensureAudioPermission()

        webView.loadUrl(prefs.startUrl)
        maybeStartLockTask()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val urlChanged = applyLaunchIntentExtras(intent)
        if (urlChanged && ::webView.isInitialized) {
            webView.loadUrl(prefs.startUrl)
        }
    }

    private fun applyLaunchIntentExtras(launchIntent: Intent?): Boolean {
        if (launchIntent == null) return false
        var urlChanged = false
        launchIntent.getStringExtra("url")?.trim()?.takeIf { it.isNotEmpty() }?.let { newUrl ->
            if (newUrl != prefs.startUrl) {
                prefs.startUrl = newUrl
                urlChanged = true
            }
        }
        launchIntent.getStringExtra("table_id")?.trim()?.takeIf { it.isNotEmpty() }?.let { newTable ->
            prefs.tableId = newTable
        }
        return urlChanged
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
            useWideViewPort = true
            loadWithOverviewMode = true
        }
        webView.addJavascriptInterface(bridge, "RestophoneDevice")
        webView.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                val payload = JSONObject().apply {
                    put("connected", audioController.isHandsetConnected())
                    put("name", audioController.getHandsetName())
                }
                dispatchJsEvent("handset_changed", payload)
            }
        }
        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) {
                val allowed = request.resources.filter {
                    it == PermissionRequest.RESOURCE_AUDIO_CAPTURE ||
                        it == PermissionRequest.RESOURCE_VIDEO_CAPTURE
                }.toTypedArray()
                if (allowed.isNotEmpty()) {
                    runOnUiThread { request.grant(allowed) }
                } else {
                    runOnUiThread { request.deny() }
                }
            }
        }
    }

    private fun setupMediaSession() {
        val session = MediaSession(this, "RestophoneKioskSession")
        session.setCallback(object : MediaSession.Callback() {
            override fun onMediaButtonEvent(mediaButtonIntent: Intent): Boolean {
                val keyEvent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    mediaButtonIntent.getParcelableExtra(Intent.EXTRA_KEY_EVENT, KeyEvent::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    mediaButtonIntent.getParcelableExtra(Intent.EXTRA_KEY_EVENT)
                }
                if (keyEvent != null && keyEvent.action == KeyEvent.ACTION_DOWN) {
                    return handleHandsetKey(keyEvent.keyCode, "media_session")
                }
                return super.onMediaButtonEvent(mediaButtonIntent)
            }
        })
        val state = PlaybackState.Builder()
            .setActions(
                PlaybackState.ACTION_PLAY_PAUSE or
                    PlaybackState.ACTION_PLAY or
                    PlaybackState.ACTION_PAUSE or
                    PlaybackState.ACTION_STOP
            )
            .setState(PlaybackState.STATE_PLAYING, 0L, 1.0f)
            .build()
        session.setPlaybackState(state)
        session.isActive = true
        mediaSession = session
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (event.action == KeyEvent.ACTION_DOWN && handleHandsetKey(event.keyCode, "key_event")) {
            if (event.keyCode == KeyEvent.KEYCODE_HEADSETHOOK ||
                event.keyCode == KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE ||
                event.keyCode == KeyEvent.KEYCODE_CALL ||
                event.keyCode == KeyEvent.KEYCODE_ENDCALL
            ) {
                return true
            }
        }
        return super.dispatchKeyEvent(event)
    }

    private fun handleHandsetKey(keyCode: Int, source: String): Boolean {
        val label = when (keyCode) {
            KeyEvent.KEYCODE_HEADSETHOOK -> "HEADSETHOOK"
            KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE -> "MEDIA_PLAY_PAUSE"
            KeyEvent.KEYCODE_CALL -> "CALL"
            KeyEvent.KEYCODE_ENDCALL -> "ENDCALL"
            KeyEvent.KEYCODE_VOLUME_UP -> "VOLUME_UP"
            KeyEvent.KEYCODE_VOLUME_DOWN -> "VOLUME_DOWN"
            else -> return false
        }
        val now = SystemClock.elapsedRealtime()
        if (keyCode == lastButtonKeyCode && now - lastButtonTime < 150L) {
            return true
        }
        lastButtonKeyCode = keyCode
        lastButtonTime = now

        val payload = JSONObject().apply {
            put("button", label)
            put("keyCode", keyCode)
            put("source", source)
        }
        Log.i(TAG, "Handset button: $label ($source)")
        dispatchJsEvent("handset_button", payload)
        return true
    }

    private fun dispatchJsEvent(type: String, payload: JSONObject) {
        if (!::webView.isInitialized) return
        val js = "if (typeof window.onRestophoneEvent === 'function') { " +
            "window.onRestophoneEvent(${JSONObject.quote(type)}, ${payload}); }"
        runOnUiThread {
            webView.evaluateJavascript(js, null)
        }
    }

    private fun setupCornerMenu() {
        val hotspot = findViewById<View>(R.id.staffCornerHotspot)
        hotspot.setOnClickListener {
            val now = SystemClock.elapsedRealtime()
            if (now - firstCornerTapAt > 3000L) {
                cornerTapCount = 0
                firstCornerTapAt = now
            }
            cornerTapCount++
            if (cornerTapCount >= 5) {
                cornerTapCount = 0
                showStaffMenu()
            }
        }
    }

    fun showStaffMenu() {
        if (isFinishing || isDestroyed) return
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 24, 48, 8)
        }
        val tableLabel = TextView(this).apply { text = "Table ID" }
        val tableInput = EditText(this).apply { setText(prefs.tableId) }
        val urlLabel = TextView(this).apply { text = "Start URL" }
        val urlInput = EditText(this).apply { setText(prefs.startUrl) }

        container.addView(tableLabel)
        container.addView(tableInput)
        container.addView(urlLabel)
        container.addView(urlInput)

        AlertDialog.Builder(this)
            .setTitle("Restophone Staff Menu")
            .setView(container)
            .setPositiveButton("Save & Reload") { _, _ ->
                prefs.tableId = tableInput.text.toString()
                prefs.startUrl = urlInput.text.toString()
                webView.loadUrl(prefs.startUrl)
            }
            .setNeutralButton("Test Loud Ring") { _, _ ->
                audioController.startRing(null)
            }
            .setNegativeButton("Actions") { _, _ ->
                showQuickActionsDialog()
            }
            .show()
    }

    private fun showQuickActionsDialog() {
        val items = arrayOf("Stop Ring", "Reload Page", "Exit App")
        AlertDialog.Builder(this)
            .setTitle("Restophone Actions")
            .setItems(items) { _, which ->
                when (which) {
                    0 -> audioController.stopRing()
                    1 -> webView.reload()
                    2 -> {
                        audioController.release()
                        try { stopLockTask() } catch (_: Exception) {}
                        finish()
                    }
                }
            }
            .show()
    }

    private fun ensureAudioPermission() {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.RECORD_AUDIO), 1001)
        }
    }

    private fun maybeStartLockTask() {
        if (!prefs.lockTaskEnabled) return
        val dpm = getSystemService(Context.DEVICE_POLICY_SERVICE) as DevicePolicyManager
        if (dpm.isDeviceOwnerApp(packageName)) {
            dpm.setLockTaskPackages(
                android.content.ComponentName(this, KioskDeviceAdminReceiver::class.java),
                arrayOf(packageName)
            )
            startLockTask()
        }
    }

    private fun applyImmersiveMode() {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        val controller = WindowInsetsControllerCompat(window, window.decorView)
        controller.hide(WindowInsetsCompat.Type.systemBars())
        controller.systemBarsBehavior =
            WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) {
            applyImmersiveMode()
        }
    }

    override fun onDestroy() {
        mediaSession?.release()
        mediaSession = null
        audioController.release()
        webView.destroy()
        super.onDestroy()
    }

    companion object {
        private const val TAG = "RestophoneMain"
    }
}
