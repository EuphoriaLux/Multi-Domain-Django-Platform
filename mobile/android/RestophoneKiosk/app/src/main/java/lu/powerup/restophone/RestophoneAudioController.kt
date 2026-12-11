package lu.powerup.restophone

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log

/**
 * Manages loudspeaker ringing and USB/wired handset voice routing for Restophone.
 *
 * Ringing uses USAGE_NOTIFICATION_RINGTONE so Android plays it through the built-in
 * speaker even when a USB-C handset is plugged in. Active calls switch AudioManager
 * to MODE_IN_COMMUNICATION and pin the communication device to the USB/wired handset.
 */
class RestophoneAudioController(
    private val context: Context,
    private val onHandsetChanged: (connected: Boolean, name: String) -> Unit
) {
    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val mainHandler = Handler(Looper.getMainLooper())

    private var ringPlayer: MediaPlayer? = null
    private var callFocusRequest: AudioFocusRequest? = null

    @Volatile
    var isRinging: Boolean = false
        private set

    @Volatile
    var isCallActive: Boolean = false
        private set

    private val deviceCallback = object : AudioDeviceCallback() {
        override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>) {
            notifyHandsetState()
        }

        override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) {
            notifyHandsetState()
        }
    }

    init {
        audioManager.registerAudioDeviceCallback(deviceCallback, mainHandler)
    }

    private fun findHandsetOutputDevice(): AudioDeviceInfo? {
        val outputs = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
        return outputs.firstOrNull { info ->
            info.type == AudioDeviceInfo.TYPE_USB_HEADSET ||
                info.type == AudioDeviceInfo.TYPE_USB_DEVICE ||
                info.type == AudioDeviceInfo.TYPE_WIRED_HEADSET ||
                info.type == AudioDeviceInfo.TYPE_WIRED_HEADPHONES
        }
    }

    fun isHandsetConnected(): Boolean = findHandsetOutputDevice() != null

    fun getHandsetName(): String {
        val dev = findHandsetOutputDevice() ?: return ""
        val product = dev.productName?.toString()?.trim().orEmpty()
        val typeLabel = when (dev.type) {
            AudioDeviceInfo.TYPE_USB_HEADSET -> "USB Headset"
            AudioDeviceInfo.TYPE_USB_DEVICE -> "USB Audio"
            AudioDeviceInfo.TYPE_WIRED_HEADSET -> "Wired Headset"
            AudioDeviceInfo.TYPE_WIRED_HEADPHONES -> "Wired Headphones"
            else -> "Handset"
        }
        return if (product.isNotEmpty()) "$product ($typeLabel)" else typeLabel
    }

    private fun notifyHandsetState() {
        val connected = isHandsetConnected()
        val name = getHandsetName()
        Log.i(TAG, "Audio devices changed: connected=$connected name=$name")
        if (isCallActive && connected) {
            pinCommunicationHandset()
        }
        onHandsetChanged(connected, name)
    }

    fun startRing(customUrl: String? = null) {
        stopRing()
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                audioManager.clearCommunicationDevice()
            }
            audioManager.mode = AudioManager.MODE_NORMAL
            val maxVol = audioManager.getStreamMaxVolume(AudioManager.STREAM_RING)
            try {
                audioManager.setStreamVolume(AudioManager.STREAM_RING, maxVol, 0)
            } catch (se: SecurityException) {
                Log.w(TAG, "Unable to boost STREAM_RING (DND policy): ${se.message}")
            }

            val ringAttrs = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build()

            val player = MediaPlayer()
            player.setAudioAttributes(ringAttrs)
            player.isLooping = true

            val url = customUrl?.trim().orEmpty()
            if (url.isNotEmpty()) {
                player.setOnPreparedListener { mp ->
                    isRinging = true
                    mp.start()
                }
                player.setOnErrorListener { _, what, extra ->
                    Log.w(TAG, "Custom ringtone URL failed ($what/$extra), falling back to bundled bell")
                    playBundledBell(ringAttrs)
                    true
                }
                player.setDataSource(url)
                ringPlayer = player
                player.prepareAsync()
            } else {
                playBundledBellInto(player, ringAttrs)
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start ringtone: ${e.message}", e)
            stopRing()
        }
    }

    private fun playBundledBell(ringAttrs: AudioAttributes) {
        stopRing()
        try {
            playBundledBellInto(MediaPlayer(), ringAttrs)
        } catch (e: Exception) {
            Log.e(TAG, "Bundled bell fallback failed: ${e.message}", e)
        }
    }

    private fun playBundledBellInto(player: MediaPlayer, ringAttrs: AudioAttributes) {
        context.resources.openRawResourceFd(R.raw.retro_bell).use { afd ->
            player.setAudioAttributes(ringAttrs)
            player.setDataSource(afd.fileDescriptor, afd.startOffset, afd.length)
            player.isLooping = true
            player.prepare()
            ringPlayer = player
            isRinging = true
            player.start()
        }
    }

    fun stopRing() {
        isRinging = false
        val player = ringPlayer
        ringPlayer = null
        if (player != null) {
            try {
                if (player.isPlaying) {
                    player.stop()
                }
            } catch (_: IllegalStateException) {
            }
            try {
                player.release()
            } catch (_: Exception) {
            }
        }
    }

    fun setCallActive(active: Boolean) {
        isCallActive = active
        if (active) {
            stopRing()
            requestCallFocus()
            audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
            pinCommunicationHandset()
            Log.i(TAG, "Call mode ACTIVE (handset=${getHandsetName()})")
        } else {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                audioManager.clearCommunicationDevice()
            }
            audioManager.mode = AudioManager.MODE_NORMAL
            abandonCallFocus()
            Log.i(TAG, "Call mode ENDED")
        }
    }

    private fun pinCommunicationHandset() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return
        val commDevices = audioManager.availableCommunicationDevices
        val target = commDevices.firstOrNull {
            it.type == AudioDeviceInfo.TYPE_USB_HEADSET ||
                it.type == AudioDeviceInfo.TYPE_USB_DEVICE ||
                it.type == AudioDeviceInfo.TYPE_WIRED_HEADSET
        }
        if (target != null) {
            val ok = audioManager.setCommunicationDevice(target)
            Log.i(TAG, "setCommunicationDevice(${target.productName}) -> $ok")
        }
    }

    private fun requestCallFocus() {
        if (callFocusRequest != null) return
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
        val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
            .setAudioAttributes(attrs)
            .build()
        callFocusRequest = req
        audioManager.requestAudioFocus(req)
    }

    private fun abandonCallFocus() {
        callFocusRequest?.let { req ->
            audioManager.abandonAudioFocusRequest(req)
        }
        callFocusRequest = null
    }

    fun release() {
        stopRing()
        setCallActive(false)
        try {
            audioManager.unregisterAudioDeviceCallback(deviceCallback)
        } catch (_: Exception) {
        }
    }

    companion object {
        private const val TAG = "RestophoneAudio"
    }
}
