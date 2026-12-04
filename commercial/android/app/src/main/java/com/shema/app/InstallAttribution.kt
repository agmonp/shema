package com.shema.app

import android.content.Context
import com.android.installreferrer.api.InstallReferrerClient
import com.android.installreferrer.api.InstallReferrerStateListener

/**
 * Which landing page / campaign led to this install, from Google Play's Install Referrer (2026-12-03).
 *
 * The Play Store app on this phone answers over a local service binding: nothing is sent over the internet,
 * by Shema or for Shema. The answer is stored in Prefs only (local SharedPreferences) and shown to the user only in
 * "Copy support & feedback info". Asked once per install; any failure (emulator, sideloaded APK, no Play Store,
 * Play too old) is silent and never delays the app.
 */
object InstallAttribution {
    fun captureOnce(c: Context) {
        val app = c.applicationContext
        if (Prefs.referrerChecked(app)) return
        val client = try { InstallReferrerClient.newBuilder(app).build() } catch (e: Exception) { return }
        try {
            client.startConnection(object : InstallReferrerStateListener {
                override fun onInstallReferrerSetupFinished(code: Int) {
                    try {
                        when (code) {
                            InstallReferrerClient.InstallReferrerResponse.OK -> {
                                Prefs.setInstallReferrer(app, client.installReferrer?.installReferrer.orEmpty())
                                Prefs.setReferrerChecked(app)
                            }
                            // this install has no Play referrer (sideloaded, Play missing / too old): do not ask again
                            InstallReferrerClient.InstallReferrerResponse.FEATURE_NOT_SUPPORTED,
                            InstallReferrerClient.InstallReferrerResponse.DEVELOPER_ERROR,
                            InstallReferrerClient.InstallReferrerResponse.PERMISSION_ERROR -> Prefs.setReferrerChecked(app)
                            // SERVICE_UNAVAILABLE and the rest: try again on the next start
                        }
                    } catch (e: Exception) { }
                    finally { try { client.endConnection() } catch (e: Exception) { } }
                }
                override fun onInstallReferrerServiceDisconnected() { }     // next start tries again
            })
        } catch (e: Exception) { try { client.endConnection() } catch (x: Exception) { } }
    }
}
