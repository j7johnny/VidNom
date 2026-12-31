package io.github.j7johnny.vidnom.core.ui

import android.annotation.SuppressLint
import android.app.Activity
import android.graphics.Bitmap
import android.os.Message
import android.webkit.*
import androidx.compose.runtime.*
import io.github.j7johnny.vidnom.core.link.Rules
import io.github.j7johnny.vidnom.core.web.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.net.URLEncoder

/** 嗅探分頁的瀏覽器。切換分頁時保留網頁，離開時暫停播放。 */
@SuppressLint("ViewConstructor")
class Browser(private val host: Activity, rules: Rules, private val scope: CoroutineScope, private val onPassed: (String) -> Unit) {
    val nose = Nose(rules, scope)
    var url by mutableStateOf(""); private set
    var title by mutableStateOf(""); private set
    var progress by mutableIntStateOf(100); private set
    var popup by mutableStateOf<String?>(null)
    private var checking: String? = null   // 等使用者完成驗證的網站

    private var made by mutableStateOf<WebView?>(null)
    val web: WebView get() = made ?: make().also { made = it }
    private fun make() = WebView(host).also { w ->
        setUpWeb(w, nose, keep = false); hearWorkers { nose }
        w.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(v: WebView, r: WebResourceRequest): WebResourceResponse? { nose.request(r.url.toString(), r.requestHeaders); return null }
            override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest) = r.url.scheme !in setOf("http", "https", "about", "blob", "data")   // 不讓網頁跳去開別的 App
            override fun onPageStarted(v: WebView, u: String, f: Bitmap?) { if (u == "about:blank") return; if (Classify.key(u) != Classify.key(nose.page)) nose.clear(u); url = u; title = "" }
            override fun doUpdateVisitedHistory(v: WebView, u: String, r: Boolean) { if (u == "about:blank") return; url = u; nose.page = u }
            /** 記憶體不足時系統會收掉網頁程序；不處理的話整個 App 會被一起關掉。 */
            override fun onRenderProcessGone(v: WebView, d: RenderProcessGoneDetail): Boolean {
                val back = url; (v.parent as? android.view.ViewGroup)?.removeView(v); v.destroy(); progress = 100; if (made === v) { made = null; if (back.isNotEmpty()) { if (shown) web.loadUrl(back) else reload = back } }; return true }
            override fun onPageFinished(v: WebView, u: String) { title = v.title.orEmpty(); check() }
        }
        w.webChromeClient = object : WebChromeClient() {
            override fun getDefaultVideoPoster() = Bitmap.createBitmap(1, 1, Bitmap.Config.ARGB_8888)   // 不要顯示系統的灰色播放圖
            override fun onProgressChanged(v: WebView, p: Int) { progress = p }
            override fun onReceivedTitle(v: WebView, t: String?) { title = t.orEmpty(); check() }
            /** 新視窗多半是廣告：同網站的直接開，其他先擋下來讓使用者決定。 */
            override fun onCreateWindow(v: WebView, d: Boolean, g: Boolean, m: Message): Boolean {
                if (!g) return false
                val probe = WebView(host)
                probe.webViewClient = object : WebViewClient() { override fun shouldOverrideUrlLoading(p: WebView, r: WebResourceRequest): Boolean {
                    val to = r.url.toString(); if (r.url.host?.removePrefix("www.") == hostOf(url)) v.loadUrl(to) else if (to.startsWith("http")) popup = to
                    p.post { p.destroy() }; return true } }
                (m.obj as WebView.WebViewTransport).webView = probe; m.sendToTarget(); return true
            }
        }
    }
    private var shown = false; private var reload: String? = null   // 不在畫面上時先不重開，等使用者回來
    val started get() = url.isNotEmpty()
    val challenged get() = Classify.isChallenge(title)
    private fun hostOf(u: String) = u.toHttpUrlOrNull()?.host?.removePrefix("www.")
    private fun check() { scope.launch { delay(1500); passed() } }   // 網頁不在畫面上也要能檢查
    private fun passed() { val h = checking ?: return; if (title.isNotBlank() && !challenged && progress == 100 && hostOf(url) == h) { checking = null; onPassed(h) } }

    fun go(text: String) {
        val t = text.trim(); if (t.isEmpty()) return
        val to = when { t.startsWith("http://") || t.startsWith("https://") -> t; ' ' !in t && '.' in t -> "https://$t"; else -> "https://www.google.com/search?q=" + URLEncoder.encode(t, "UTF-8") }
        nose.clear(to); url = to; title = ""; web.loadUrl(to)
    }
    fun verify(page: String) { checking = hostOf(page); go(page) }
    fun back(): Boolean = started && web.canGoBack().also { if (it) web.goBack() }
    fun show(on: Boolean) { shown = on; if (!started) return; if (on) reload?.let { reload = null; web.loadUrl(it) }; if (on) web.onResume() else web.onPause() }
    fun wipe(done: () -> Unit) { CookieManager.getInstance().removeAllCookies { CookieManager.getInstance().flush(); done() }; WebStorage.getInstance().deleteAllData(); if (started) { web.clearCache(true); web.clearHistory(); web.loadUrl("about:blank"); nose.clear("") }; url = "" }
    fun close() { if (started) web.destroy() }
}
