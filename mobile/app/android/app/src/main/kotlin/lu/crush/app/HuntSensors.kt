package lu.crush.app

import android.app.Activity
import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.media.MediaPlayer
import android.view.Surface
import android.view.WindowManager
import io.flutter.FlutterInjector
import io.flutter.plugin.common.BinaryMessenger
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodChannel
import java.io.IOException
import kotlin.math.atan2

/**
 * The native half of `lib/src/guide.dart`: where the phone points, a screen that
 * stays on meanwhile, and the sound when a team has arrived.
 */
class HuntSensors(private val activity: Activity, messenger: BinaryMessenger) :
    EventChannel.StreamHandler, SensorEventListener {

    private val sensors = activity.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private var headings: EventChannel.EventSink? = null
    private val rotation = FloatArray(9)
    private val upright = FloatArray(9)

    init {
        EventChannel(messenger, "lu.crush.app/heading").setStreamHandler(this)
        MethodChannel(messenger, "lu.crush.app/hunt").setMethodCallHandler { call, result ->
            when (call.method) {
                "arrived" -> {
                    play(call.arguments as String)
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }
    }

    override fun onListen(arguments: Any?, events: EventChannel.EventSink) {
        headings = events
        activity.window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        // Phones without a compass have none, and then no heading comes.
        sensors.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)?.let {
            sensors.registerListener(this, it, SAMPLING_MICROSECONDS)
        }
    }

    override fun onCancel(arguments: Any?) {
        headings = null
        activity.window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        sensors.unregisterListener(this)
    }

    override fun onAccuracyChanged(sensor: Sensor, accuracy: Int) = Unit

    override fun onSensorChanged(event: SensorEvent) {
        SensorManager.getRotationMatrixFromVector(rotation, event.values)
        val (x, y) = screenAxes()
        SensorManager.remapCoordinateSystem(rotation, x, y, upright)
        // The upper edge of the screen plus the way the camera looks. One of the
        // two is level however the phone is held, flat or upright.
        val east = upright[1] - upright[2]
        val north = upright[4] - upright[5]
        val degrees = Math.toDegrees(atan2(east, north).toDouble())
        headings?.success((degrees + 360) % 360)
    }

    @Suppress("DEPRECATION")
    private fun screenAxes(): Pair<Int, Int> =
        when (activity.windowManager.defaultDisplay.rotation) {
            Surface.ROTATION_90 -> SensorManager.AXIS_Y to SensorManager.AXIS_MINUS_X
            Surface.ROTATION_180 -> SensorManager.AXIS_MINUS_X to SensorManager.AXIS_MINUS_Y
            Surface.ROTATION_270 -> SensorManager.AXIS_MINUS_Y to SensorManager.AXIS_X
            else -> SensorManager.AXIS_X to SensorManager.AXIS_Y
        }

    private fun play(asset: String) {
        val key = FlutterInjector.instance().flutterLoader().getLookupKeyForAsset(asset)
        val player = MediaPlayer()
        player.setOnCompletionListener { it.release() }
        try {
            activity.assets.openFd(key).use {
                player.setDataSource(it.fileDescriptor, it.startOffset, it.length)
            }
            player.setOnPreparedListener { it.start() }
            player.prepareAsync()
        } catch (_: IOException) {
            // The phone still buzzes.
            player.release()
        }
    }

    private companion object {
        const val SAMPLING_MICROSECONDS = 100_000
    }
}
