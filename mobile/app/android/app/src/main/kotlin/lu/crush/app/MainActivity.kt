package lu.crush.app

import android.content.Intent
import android.os.Bundle
import com.google.firebase.messaging.FirebaseMessaging
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

/** Hosts the Flutter app and the native half of `lib/src/push.dart`. The other
 * half of `lib/src/guide.dart` is in [HuntSensors], that of
 * `lib/src/facebook_app.dart` in [FacebookSignIn]. */
class MainActivity : FlutterActivity() {
    private var push: MethodChannel? = null
    private var facebook: FacebookSignIn? = null
    private var openedLink: String? = null
    private var appIsListening = false

    override fun onCreate(savedInstanceState: Bundle?) {
        // Messages that arrive while the app is closed need the channel.
        MessagingService.createChannel(this)
        super.onCreate(savedInstanceState)
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        HuntSensors(this, flutterEngine.dartExecutor.binaryMessenger)
        facebook = FacebookSignIn(this, flutterEngine.dartExecutor.binaryMessenger)
        openedLink = linkBehind(intent)
        push = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "lu.crush.app/push").apply {
            setMethodCallHandler { call, result ->
                when (call.method) {
                    "openedLink" -> {
                        appIsListening = true
                        result.success(openedLink)
                        openedLink = null
                    }
                    "token" -> token(result)
                    else -> result.notImplemented()
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val link = linkBehind(intent) ?: return
        if (appIsListening) push?.invokeMethod("opened", link) else openedLink = link
    }

    @Deprecated("Facebook's library still answers this way.")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (facebook?.onActivityResult(requestCode, resultCode, data) == true) return
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
    }

    /** What a tapped notification points to: the "url" crush.lu sent along. */
    private fun linkBehind(intent: Intent): String? {
        // Coming back through the list of recent apps repeats the old intent.
        val repeated = intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY != 0
        return if (repeated) null else intent.getStringExtra(MessagingService.LINK)
    }

    // Firebase would rather have installation ids, but crush.lu sends to tokens.
    @Suppress("DEPRECATION")
    private fun token(result: MethodChannel.Result) {
        FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
            if (task.isSuccessful) {
                result.success(task.result)
            } else {
                result.error("no_token", task.exception?.message, null)
            }
        }
    }
}
