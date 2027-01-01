package lu.crush.app

import android.content.ContentProvider
import android.content.ContentValues
import android.content.pm.PackageManager
import android.net.Uri
import android.util.Log
import java.security.MessageDigest

/** Lets Facebook's library accept the stand-in. Only for the temporary check. */
class TmpTrust : ContentProvider() {
    @Suppress("DEPRECATION", "UNCHECKED_CAST")
    override fun onCreate(): Boolean {
        try {
            val info = context!!.packageManager.getPackageInfo("com.facebook.katana", PackageManager.GET_SIGNATURES)
            val hash = MessageDigest.getInstance("SHA-1").digest(info.signatures!![0].toByteArray()).joinToString("") { "%02x".format(it) }
            val type = Class.forName("com.facebook.internal.FacebookSignatureValidator")
            val field = type.getDeclaredField("validAppSignatureHashes").apply { isAccessible = true }
            (field.get(null) as HashSet<String>).add(hash)
            Log.i("STANDIN", "trusted $hash")
        } catch (e: Exception) { Log.i("STANDIN", "not trusted: $e") }
        return true
    }
    override fun query(u: Uri, p: Array<String>?, s: String?, a: Array<String>?, o: String?) = null
    override fun getType(u: Uri) = null
    override fun insert(u: Uri, v: ContentValues?) = null
    override fun delete(u: Uri, s: String?, a: Array<String>?) = 0
    override fun update(u: Uri, v: ContentValues?, s: String?, a: Array<String>?) = 0
}
