package com.hafinance.mobile

import android.content.Intent
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.SwitchCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

class SettingsActivity : AppCompatActivity() {

    private val executor = Executors.newSingleThreadExecutor()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_settings)

        val inputUrl = findViewById<EditText>(R.id.inputServerUrl)
        val btnTest = findViewById<Button>(R.id.btnTest)
        val txtResult = findViewById<TextView>(R.id.txtTestResult)
        val switchBio = findViewById<SwitchCompat>(R.id.switchBiometric)
        val btnSave = findViewById<Button>(R.id.btnSave)

        inputUrl.setText(Prefs.getServerUrl(this))
        switchBio.isChecked = Prefs.isBiometricEnabled(this)

        btnTest.setOnClickListener {
            val base = Prefs.normalizeServerUrl(inputUrl.text.toString())
            if (base.isEmpty()) {
                txtResult.setTextColor(ContextCompat.getColor(this, R.color.hf_danger))
                txtResult.text = "Entre d'abord l'adresse du serveur."
                return@setOnClickListener
            }
            btnTest.isEnabled = false
            txtResult.setTextColor(ContextCompat.getColor(this, R.color.hf_muted))
            txtResult.text = "Test de connexion vers $base/api/health ..."

            executor.execute {
                val outcome = testHealthEndpoint(base)
                runOnUiThread {
                    btnTest.isEnabled = true
                    if (outcome.first) {
                        txtResult.setTextColor(ContextCompat.getColor(this, R.color.hf_success))
                    } else {
                        txtResult.setTextColor(ContextCompat.getColor(this, R.color.hf_danger))
                    }
                    txtResult.text = outcome.second
                }
            }
        }

        btnSave.setOnClickListener {
            val base = Prefs.normalizeServerUrl(inputUrl.text.toString())
            if (base.isEmpty()) {
                txtResult.setTextColor(ContextCompat.getColor(this, R.color.hf_danger))
                txtResult.text = "Adresse serveur invalide."
                return@setOnClickListener
            }
            Prefs.setServerUrl(this, base)
            Prefs.setBiometricEnabled(this, switchBio.isChecked)

            val intent = Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_NEW_TASK
                putExtra("skip_biometric_once", true)
            }
            startActivity(intent)
            finish()
        }
    }

    private fun testHealthEndpoint(baseUrl: String): Pair<Boolean, String> {
        return try {
            val conn = (URL("$baseUrl/api/health").openConnection() as HttpURLConnection).apply {
                connectTimeout = 5000
                readTimeout = 5000
                requestMethod = "GET"
            }
            val code = conn.responseCode
            if (code in 200..299) {
                val body = conn.inputStream.bufferedReader().use { it.readText() }
                val version = try {
                    JSONObject(body).optString("version", "?")
                } catch (_: Exception) {
                    "?"
                }
                true to "Connexion réussie ! HAFinance v$version détecté."
            } else {
                false to "Erreur HTTP $code sur $baseUrl/api/health"
            }
        } catch (e: Exception) {
            false to "Impossible de joindre $baseUrl (${e.localizedMessage ?: "réseau / VPN"})"
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        executor.shutdownNow()
    }
}
