package com.hafinance.mobile

import android.content.Context

object Prefs {
    private const val FILE_NAME = "hafinance_prefs"
    private const val KEY_SERVER_URL = "server_url"
    private const val KEY_BIOMETRIC = "biometric_enabled"

    private fun prefs(context: Context) =
        context.getSharedPreferences(FILE_NAME, Context.MODE_PRIVATE)

    fun getServerUrl(context: Context): String =
        prefs(context).getString(KEY_SERVER_URL, "")?.trim().orEmpty()

    fun setServerUrl(context: Context, rawUrl: String) {
        prefs(context).edit().putString(KEY_SERVER_URL, normalizeServerUrl(rawUrl)).apply()
    }

    fun isBiometricEnabled(context: Context): Boolean =
        prefs(context).getBoolean(KEY_BIOMETRIC, false)

    fun setBiometricEnabled(context: Context, enabled: Boolean) {
        prefs(context).edit().putBoolean(KEY_BIOMETRIC, enabled).apply()
    }

    fun normalizeServerUrl(raw: String): String {
        var s = raw.trim()
        if (s.isEmpty()) return ""
        if (!s.startsWith("http://", ignoreCase = true) && !s.startsWith("https://", ignoreCase = true)) {
            s = "http://$s"
        }
        s = s.trimEnd('/')
        if (s.endsWith("/m", ignoreCase = true)) {
            s = s.dropLast(2).trimEnd('/')
        }
        return s
    }

    fun buildMobileUrl(baseUrl: String): String {
        val norm = normalizeServerUrl(baseUrl)
        return if (norm.isEmpty()) "" else "$norm/m/"
    }
}
