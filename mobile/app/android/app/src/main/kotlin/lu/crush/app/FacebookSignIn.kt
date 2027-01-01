package lu.crush.app

import android.app.Activity
import android.content.Intent
import com.facebook.CallbackManager
import com.facebook.FacebookCallback
import com.facebook.FacebookException
import com.facebook.FacebookSdk
import com.facebook.Profile
import com.facebook.ProfileTracker
import com.facebook.login.LoginManager
import com.facebook.login.LoginResult
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.MethodChannel

/** The native half of `lib/src/facebook_app.dart`: asks the Facebook app who the
 * member is. Facebook's library starts with the first tap on the button, never
 * with the app; the manifest keeps it from reporting anything else. */
class FacebookSignIn(private val activity: Activity, messenger: BinaryMessenger) :
    FacebookCallback<LoginResult> {
    private val answers = CallbackManager.Factory.create()
    private var waiting: MethodChannel.Result? = null

    // The library looks up the member's name after a sign-in and would keep it.
    private val forgetName by lazy {
        object : ProfileTracker() {
            override fun onCurrentProfileChanged(oldProfile: Profile?, currentProfile: Profile?) {
                if (currentProfile != null) Profile.setCurrentProfile(null)
            }
        }
    }

    init {
        MethodChannel(messenger, "lu.crush.app/facebook").setMethodCallHandler { call, result ->
            when (call.method) {
                "isInstalled" -> result.success(isInstalled())
                "signIn" -> signIn(
                    call.argument<String>("appId").orEmpty(),
                    call.argument<String>("clientToken").orEmpty(),
                    result,
                )
                else -> result.notImplemented()
            }
        }
    }

    private fun isInstalled() =
        activity.packageManager.getLaunchIntentForPackage("com.facebook.katana") != null

    private fun signIn(appId: String, clientToken: String, result: MethodChannel.Result) {
        answer { success(null) }
        waiting = result
        try {
            FacebookSdk.setApplicationId(appId)
            FacebookSdk.setClientToken(clientToken)
            // Deprecated in favour of starting together with the app.
            @Suppress("DEPRECATION")
            FacebookSdk.sdkInitialize(activity.applicationContext)
            // The Facebook app can answer with a code that the library has to
            // exchange at Facebook. Without this it refuses to ask.
            FacebookSdk.fullyInitialize()
            forgetName.startTracking()
            LoginManager.getInstance().apply {
                registerCallback(answers, this@FacebookSignIn)
                logInWithReadPermissions(activity, listOf("public_profile", "email"))
            }
        } catch (error: FacebookException) {
            onError(error)
        }
    }

    /** True if the result came from Facebook. */
    fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) =
        waiting != null && answers.onActivityResult(requestCode, resultCode, data)

    override fun onSuccess(result: LoginResult) {
        // crush.lu needs the token once. Kept here, it would sign the next
        // person who uses this phone in as this one.
        LoginManager.getInstance().logOut()
        answer { success(result.accessToken.token) }
    }

    override fun onCancel() = answer { success(null) }

    override fun onError(error: FacebookException) =
        answer { error("facebook", error.message, null) }

    private fun answer(say: MethodChannel.Result.() -> Unit) {
        waiting?.say()
        waiting = null
    }
}
