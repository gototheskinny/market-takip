package com.cankiri.markettakip

import android.annotation.SuppressLint
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var swipeRefresh: SwipeRefreshLayout
    private val appUrl: String = BuildConfig.APP_URL
    private val appHost: String? by lazy { Uri.parse(appUrl).host }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        swipeRefresh = findViewById(R.id.swipeRefresh)
        webView = findViewById(R.id.webView)

        swipeRefresh.setColorSchemeColors(Color.parseColor("#10b981"))
        swipeRefresh.setProgressBackgroundColorSchemeColor(Color.parseColor("#131a22"))
        swipeRefresh.setOnChildScrollUpCallback { _, _ -> webView.scrollY > 0 }
        swipeRefresh.setOnRefreshListener {
            webView.reload()
        }

        webView.setBackgroundColor(Color.parseColor("#0b0f14"))
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            cacheMode = WebSettings.LOAD_DEFAULT
            useWideViewPort = true
            loadWithOverviewMode = true
        }

        webView.webChromeClient = WebChromeClient()
        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return false
                if (uri.scheme == "http" || uri.scheme == "https") {
                    if (appHost != null && uri.host.equals(appHost, ignoreCase = true)) {
                        return false
                    }
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                    return true
                }
                return false
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                swipeRefresh.isRefreshing = false
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?
            ) {
                if (request?.isForMainFrame == true) {
                    swipeRefresh.isRefreshing = false
                    showOfflinePage()
                }
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (webView.canGoBack()) {
                    webView.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })

        if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState)
        } else {
            webView.loadUrl(appUrl)
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        webView.saveState(outState)
    }

    private fun showOfflinePage() {
        val html = """
            <!DOCTYPE html>
            <html lang="tr">
            <head>
              <meta charset="UTF-8" />
              <meta name="viewport" content="width=device-width, initial-scale=1" />
              <style>
                body {
                  margin: 0; min-height: 100vh; display: flex; align-items: center;
                  justify-content: center; background: #0b0f14; color: #e2e8f0;
                  font-family: sans-serif; padding: 24px; text-align: center;
                }
                .box {
                  background: #131a22; border: 1px solid #1e293b; border-radius: 16px;
                  padding: 24px; max-width: 340px;
                }
                h2 { margin: 0 0 8px 0; font-size: 18px; }
                p { margin: 0 0 18px 0; font-size: 14px; color: #94a3b8; }
                button {
                  background: #10b981; color: #042f2e; border: none; border-radius: 10px;
                  padding: 11px 20px; font-weight: 700; font-size: 14px;
                }
              </style>
            </head>
            <body>
              <div class="box">
                <h2>Bağlantı Kurulamadı</h2>
                <p>İnternet bağlantını kontrol edip tekrar deneyebilirsin. İlk yayın için GitHub Pages'in açılmış olması gerekir.</p>
                <button onclick="location.href='$appUrl'">Tekrar Dene</button>
              </div>
            </body>
            </html>
        """.trimIndent()
        webView.loadDataWithBaseURL(null, html, "text/html", "UTF-8", null)
    }
}
