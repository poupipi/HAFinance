package com.hafinance.mobile

import android.annotation.SuppressLint
import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.view.View
import android.webkit.JavascriptInterface
import android.webkit.URLUtil
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var swipeRefresh: SwipeRefreshLayout
    private lateinit var errorContainer: LinearLayout
    private lateinit var errorDetail: TextView
    private lateinit var lockContainer: LinearLayout

    private var serverBaseUrl: String = ""
    private var unlockedThisSession: Boolean = false
    private var loadedInitialPage: Boolean = false

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        serverBaseUrl = Prefs.getServerUrl(this)
        if (serverBaseUrl.isEmpty()) {
            startActivity(Intent(this, SettingsActivity::class.java))
            finish()
            return
        }

        if (intent.getBooleanExtra("skip_biometric_once", false)) {
            unlockedThisSession = true
        }

        setContentView(R.layout.activity_main)

        webView = findViewById(R.id.webView)
        swipeRefresh = findViewById(R.id.swipeRefresh)
        errorContainer = findViewById(R.id.errorContainer)
        errorDetail = findViewById(R.id.errorDetail)
        lockContainer = findViewById(R.id.lockContainer)

        setupWebView()
        setupSwipeRefresh()
        setupBackNavigation()

        findViewById<Button>(R.id.btnRetry).setOnClickListener {
            hideError()
            loadMobileHome()
        }
        findViewById<Button>(R.id.btnOpenSettings).setOnClickListener {
            openSettingsScreen()
        }
        findViewById<Button>(R.id.btnUnlock).setOnClickListener {
            triggerBiometricPrompt()
        }

        if (Prefs.isBiometricEnabled(this) && !unlockedThisSession) {
            lockContainer.visibility = View.VISIBLE
            triggerBiometricPrompt()
        } else {
            unlockedThisSession = true
            loadMobileHome()
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun setupWebView() {
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            cacheMode = WebSettings.LOAD_DEFAULT
            useWideViewPort = true
            loadWithOverviewMode = true
            builtInZoomControls = false
            displayZoomControls = false
        }

        webView.addJavascriptInterface(AndroidBridge(), "HAFinanceAndroid")
        webView.webChromeClient = WebChromeClient()

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val targetUri = request?.url ?: return false
                val targetHost = targetUri.host.orEmpty()
                val serverHost = Uri.parse(serverBaseUrl).host.orEmpty()
                // Open external links (e.g. Amazon product/order URLs) in external browser / Amazon app
                if (targetHost.isNotEmpty() && !targetHost.equals(serverHost, ignoreCase = true)) {
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, targetUri))
                    } catch (_: Exception) {
                        Toast.makeText(this@MainActivity, "Impossible d'ouvrir le lien externe", Toast.LENGTH_SHORT).show()
                    }
                    return true
                }
                return false
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                swipeRefresh.isRefreshing = false
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?
            ) {
                super.onReceivedError(view, request, error)
                if (request?.isForMainFrame == true) {
                    swipeRefresh.isRefreshing = false
                    showError(error?.description?.toString() ?: getString(R.string.error_desc))
                }
            }
        }

        webView.setDownloadListener { url, _, contentDisposition, mimeType, _ ->
            try {
                val req = DownloadManager.Request(Uri.parse(url)).apply {
                    setMimeType(mimeType)
                    val fname = URLUtil.guessFileName(url, contentDisposition, mimeType)
                    setTitle(fname)
                    setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fname)
                }
                val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
                dm.enqueue(req)
                Toast.makeText(this, "Téléchargement lancé...", Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                Toast.makeText(this, "Téléchargement impossible : ${e.localizedMessage}", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun setupSwipeRefresh() {
        swipeRefresh.setColorSchemeColors(ContextCompat.getColor(this, R.color.hf_primary))
        swipeRefresh.setProgressBackgroundColorSchemeColor(ContextCompat.getColor(this, R.color.hf_card))
        swipeRefresh.setOnChildScrollUpCallback { _, _ -> webView.scrollY > 0 }
        swipeRefresh.setOnRefreshListener {
            if (errorContainer.visibility == View.VISIBLE) {
                hideError()
                loadMobileHome()
            } else {
                webView.evaluateJavascript("if (window.hfRefresh) { window.hfRefresh(); 'ok'; } else { 'reload'; }") { res ->
                    if (res?.contains("reload") == true) {
                        webView.reload()
                    } else {
                        swipeRefresh.postDelayed({ swipeRefresh.isRefreshing = false }, 700)
                    }
                }
            }
        }
    }

    private fun setupBackNavigation() {
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (lockContainer.visibility == View.VISIBLE) {
                    finish()
                    return
                }
                webView.evaluateJavascript("(function(){ return window.hfHandleBack ? window.hfHandleBack() : false; })()") { result ->
                    if (result == "true") {
                        return@evaluateJavascript
                    }
                    if (webView.canGoBack()) {
                        webView.goBack()
                    } else {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                    }
                }
            }
        })
    }

    private fun triggerBiometricPrompt() {
        val authenticators =
            BiometricManager.Authenticators.BIOMETRIC_STRONG or
                BiometricManager.Authenticators.BIOMETRIC_WEAK or
                BiometricManager.Authenticators.DEVICE_CREDENTIAL

        val canAuth = BiometricManager.from(this).canAuthenticate(authenticators)
        if (canAuth != BiometricManager.BIOMETRIC_SUCCESS) {
            unlockedThisSession = true
            lockContainer.visibility = View.GONE
            if (!loadedInitialPage) loadMobileHome()
            return
        }

        val executor = ContextCompat.getMainExecutor(this)
        val prompt = BiometricPrompt(
            this,
            executor,
            object : BiometricPrompt.AuthenticationCallback() {
                override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                    unlockedThisSession = true
                    lockContainer.visibility = View.GONE
                    if (!loadedInitialPage) loadMobileHome()
                }

                override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                    Toast.makeText(this@MainActivity, errString, Toast.LENGTH_SHORT).show()
                }
            }
        )

        val info = BiometricPrompt.PromptInfo.Builder()
            .setTitle("Déverrouiller HAFinance")
            .setSubtitle("Confirme ton identité pour accéder à tes comptes")
            .setAllowedAuthenticators(authenticators)
            .build()

        prompt.authenticate(info)
    }

    private fun loadMobileHome() {
        val mobileUrl = Prefs.buildMobileUrl(serverBaseUrl)
        if (mobileUrl.isEmpty()) {
            openSettingsScreen()
            return
        }
        loadedInitialPage = true
        webView.loadUrl(mobileUrl)
    }

    private fun showError(detail: String) {
        errorDetail.text = "${getString(R.string.error_desc)}\n\n($serverBaseUrl — $detail)"
        errorContainer.visibility = View.VISIBLE
    }

    private fun hideError() {
        errorContainer.visibility = View.GONE
    }

    private fun openSettingsScreen() {
        startActivity(Intent(this, SettingsActivity::class.java))
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun openSettings() {
            runOnUiThread { openSettingsScreen() }
        }
    }
}
