package lu.crush.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage

/**
 * Shows messages that arrive while the app is open. When it is closed, Android
 * shows them without asking this class.
 */
class MessagingService : FirebaseMessagingService() {
    override fun onMessageReceived(message: RemoteMessage) {
        val content = message.notification ?: return
        // A number of its own, or a new message would replace the last one.
        // With a tag that is wanted: one notification per chat. Android itself
        // uses 0 with a tag, when the app is in the background.
        val number = System.currentTimeMillis().toInt()
        val id = if (content.tag == null) number else 0
        val open = Intent(this, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            .putExtra(LINK, message.data[LINK])
        val notification = Notification.Builder(this, getString(R.string.notification_channel))
            .setSmallIcon(R.drawable.ic_notification)
            .setColor(getColor(R.color.crush_accent))
            .setContentTitle(content.title)
            .setContentText(content.body)
            .setStyle(Notification.BigTextStyle().bigText(content.body))
            .setAutoCancel(true)
            .setContentIntent(
                PendingIntent.getActivity(this, number, open, PendingIntent.FLAG_IMMUTABLE)
            )
            .build()
        getSystemService(NotificationManager::class.java).notify(content.tag, id, notification)
    }

    companion object {
        const val LINK = "url"

        fun createChannel(context: Context) {
            val channel = NotificationChannel(
                context.getString(R.string.notification_channel),
                "Crush.lu",
                NotificationManager.IMPORTANCE_HIGH,
            )
            context.getSystemService(NotificationManager::class.java)
                .createNotificationChannel(channel)
        }
    }
}
