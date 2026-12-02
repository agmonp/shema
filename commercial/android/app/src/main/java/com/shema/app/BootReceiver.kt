package com.shema.app

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.SystemClock

/** Phone restarted / app updated: listening was stopped. Android 14+ forbids starting a microphone
 *  service from here, so ask the user with one tap (the tap opens the app, which starts it).
 *
 *  Play's Android 15 check resolves any lambda / Runnable / thread call reachable from here to every such function in
 *  the app (MainActivity's "start" included), so this file calls only Android's own APIs: the reminders are re-armed a
 *  minute later by ReminderReceiver (named by string, not ReminderReceiver::class), and Prefs is read directly.
 *  1.0.17-1.0.20 were flagged through Reminders.rearm (lambdas + a thread) and a MainActivity::class intent. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        // no Lang here (1.0.29 was flagged again): Lang is regexes + lambdas, see askToStart
        // alarms do not survive a restart / update: ReminderReceiver re-arms them
        val rearm = Intent(REARM).setComponent(ComponentName(c.packageName, "com.shema.app.ReminderReceiver"))
        c.getSystemService(AlarmManager::class.java).set(AlarmManager.ELAPSED_REALTIME, SystemClock.elapsedRealtime() + 60_000,
            PendingIntent.getBroadcast(c, 9, rearm, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
        if (!c.getSharedPreferences("home_pro", Context.MODE_PRIVATE).getBoolean("wanted", false)) return   // Prefs.wanted
        askToStart(c)
    }

    companion object {
        const val REARM = "com.shema.app.REARM"

        /** one tap opens the app, which starts listening (an activity may start a microphone service).
         *  The launcher intent, not MainActivity::class: Play's Android 15 check follows a class reference from boot
         *  code into MainActivity -> startForegroundService(ListenService) and flags it (1.0.17 / 1.0.18). */
        /** [why]: already in the user's language ("" = the phone restarted). No Lang calls here: Lang (regexes,
         *  lambdas) made Play's Android 15 check flag ListenService again (1.0.26-1.0.29); the language is read the
         *  same way Lang.init does (the saved choice, else the phone's language), with plain strings. */
        fun askToStart(c: Context, why: String = "") {
            val saved = c.getSharedPreferences("shema_lang", Context.MODE_PRIVATE).getString("lang", null)
            val sysHe = java.util.Locale.getDefault().language == "he" || java.util.Locale.getDefault().language == "iw"
            val en = if (saved != null) saved == "en" else !sysHe
            val reason = if (why.isNotEmpty()) why else if (en) "The phone restarted" else "הטלפון הופעל מחדש"
            val nm = c.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            nm.createNotificationChannel(NotificationChannel("restart", if (en) "Restart" else "הפעלה מחדש",
                NotificationManager.IMPORTANCE_HIGH))
            val launch = c.packageManager.getLaunchIntentForPackage(c.packageName) ?: return
            val open = PendingIntent.getActivity(c, 0, launch, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            nm.notify(2, Notification.Builder(c, "restart")
                .setSmallIcon(R.drawable.ic_stat)
                .setContentTitle(if (en) "Shema Pro is off" else "שמע Pro כבוי")
                .setContentText(reason + (if (en) ". Tap to start listening." else ". הקש כדי להתחיל להקשיב."))
                .setContentIntent(open).setAutoCancel(true).build())
        }
    }
}
