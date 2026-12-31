package io.github.j7johnny.vidnom.core.web

import android.annotation.SuppressLint
import android.app.Presentation
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.display.DisplayManager
import android.media.ImageReader
import android.net.Uri
import android.os.Bundle
import android.os.Message
import android.os.SystemClock
import android.view.MotionEvent
import android.view.ViewGroup
import android.webkit.*
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.hls.Hls
import io.github.j7johnny.vidnom.core.hls.Subs
import io.github.j7johnny.vidnom.core.link.Rule
import io.github.j7johnny.vidnom.core.link.Rules
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONObject
import org.json.JSONTokener
import kotlin.coroutines.resume

/** 網頁載入的一個請求，或腳本回報的一件事。可能在任何執行緒呼叫。 */
interface WebEars { fun request(url: String, headers: Map<String, String>); fun report(o: JSONObject) }

@SuppressLint("SetJavaScriptEnabled")
fun setUpWeb(w: WebView, ears: WebEars, keep: Boolean) {
    w.settings.apply {
        javaScriptEnabled = true; domStorageEnabled = true; mediaPlaybackRequiresUserGesture = !keep
        useWideViewPort = true; loadWithOverviewMode = true; builtInZoomControls = true; displayZoomControls = false
        setSupportMultipleWindows(true); mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
        allowFileAccess = false; allowContentAccess = false
    }
    Http.agent = w.settings.userAgentString
    CookieManager.getInstance().setAcceptThirdPartyCookies(w, true)
    if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER))
        WebViewCompat.addWebMessageListener(w, Scripts.PORT, setOf("*")) { _, m, _, _, _ -> m.data?.let { d -> runCatching { ears.report(JSONObject(d)) } } }
    if (WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
        WebViewCompat.addDocumentStartJavaScript(w, Scripts.WATCH, setOf("*"))
        if (keep) WebViewCompat.addDocumentStartJavaScript(w, Scripts.KEEP, setOf("*"))
    }
}
/** Service Worker 發出的請求不會經過 WebViewClient。 */
fun hearWorkers(ears: () -> WebEars?) = ServiceWorkerController.getInstance().setServiceWorkerClient(object : ServiceWorkerClient() {
    override fun shouldInterceptRequest(r: WebResourceRequest): WebResourceResponse? { ears()?.request(r.url.toString(), r.requestHeaders); return null }
})
suspend fun WebView.js(code: String): Any? = withTimeoutOrNull(5000) { suspendCancellableCoroutine { c ->
    evaluateJavascript(code) { r -> if (c.isActive) c.resume(runCatching { JSONTokener(r).nextValue() }.getOrNull().takeIf { it != JSONObject.NULL }) } } }

/** 整理聞到的媒體：去重、讀清單判斷畫質、標出廣告與 DRM。 */
class Nose(private val rules: Rules, private val scope: CoroutineScope) : WebEars {
    val found = MutableStateFlow<List<Scent>>(emptyList())
    val subs = MutableStateFlow<List<SubRef>>(emptyList())
    @Volatile var page = ""
    private val branches = HashMap<String, Boolean>()

    fun clear(newPage: String) { page = newPage; found.value = emptyList(); subs.value = emptyList(); synchronized(branches) { branches.clear() } }

    override fun request(url: String, headers: Map<String, String>) {
        Classify.media(url)?.let { add(url, it, headers) } ?: Classify.subtitle(url)?.let { addSub(url, "und", it) }
    }
    override fun report(o: JSONObject) {
        val url = o.optString("url"); if (!url.startsWith("http")) return
        val h = mapOf("Referer" to o.optString("page"))
        when (o.optString("t")) {
            "res" -> { val ct = o.optString("ct"); Classify.media(url, ct)?.let { add(url, it, h) } ?: Classify.subtitle(url, ct)?.let { addSub(url, "und", it) } }
            "sub" -> addSub(url, o.optString("lang", "und"), Classify.subtitle(url) ?: "vtt")
            "media" -> { val type = Classify.media(url) ?: MediaType.FILE; add(url, type, h)
                change(Classify.key(url)) { s -> s.copy(heights = if (s.heights.isEmpty() && o.optInt("h") > 0) listOf(o.optInt("h")) else s.heights,
                    seconds = if (s.seconds == 0.0) o.optDouble("d", 0.0) else s.seconds) } }
        }
    }
    private fun addSub(url: String, lang: String, ext: String) = subs.update { l -> if (l.any { it.url == url }) l else l + SubRef(url, lang, ext) }
    private fun change(key: String, f: (Scent) -> Scent) = found.update { l -> l.map { if (it.key == key) f(it) else it } }

    private fun add(url: String, type: MediaType, headers: Map<String, String>) {
        val key = Classify.key(url); val host = url.toHttpUrlOrNull()?.host.orEmpty(); var fresh = false
        val keep = headers.filterKeys { it.equals("Referer", true) || it.equals("Origin", true) || it.equals("User-Agent", true) }.let { h -> if (h.keys.none { it.equals("Referer", true) }) h + ("Referer" to page) else h }
        found.update { l ->
            val old = l.firstOrNull { it.key == key }; fresh = old == null
            if (old != null) l.map { if (it.key == key) it.copy(url = url) else it }   // 留最新的網址，授權較新
            else l + Scent(key, url, type, page, keep, ad = rules.isAd(host), branch = synchronized(branches) { key in branches })
        }
        if (fresh && !rules.isAd(host)) scope.launch(Dispatchers.IO) { probe(found.value.firstOrNull { it.key == key } ?: return@launch) }
    }
    private suspend fun probe(s: Scent) {
        val r = runCatching {
            when (s.type) {
                MediaType.HLS -> {
                    val t = Http.text(s.url, s.headers)
                    if (Hls.isMaster(t)) {
                        val m = Hls.master(t, s.url)
                        val kids = (m.variants.map { it.url } + m.renditions.mapNotNull { it.url }).map(Classify::key)
                        synchronized(branches) { kids.forEach { branches[it] = true } }; found.update { l -> l.map { if (it.key in kids && it.key != s.key) it.copy(branch = true) else it } }
                        val p = runCatching { Hls.media(Http.text(m.pick(null).url, s.headers), m.pick(null).url) }.getOrNull()
                        ({ x: Scent -> x.copy(heights = m.variants.map { it.height }.filter { it > 0 }.distinct().sortedDescending(), seconds = p?.seconds ?: 0.0, drm = m.drm || p?.drm == true, live = p?.live == true, probed = true) })
                    } else { val p = Hls.media(t, s.url); ({ x: Scent -> x.copy(seconds = p.seconds, drm = p.drm, live = p.live && p.segments.isNotEmpty(), probed = true) }) }
                }
                MediaType.DASH -> { val t = Http.text(s.url, s.headers)
                    ({ x: Scent -> x.copy(heights = Regex("""<Representation[^>]*\bheight="(\d+)"""").findAll(t).map { it.groupValues[1].toInt() }.distinct().sortedDescending().toList(),
                        drm = "ContentProtection" in t, live = "type=\"dynamic\"" in t, probed = true) }) }
                else -> { val (n, _) = Http.head(s.url, s.headers); ({ x: Scent -> x.copy(size = n, probed = true) }) }
            }
        }.getOrElse { if (it is CancellationException) throw it; ({ x: Scent -> x.copy(probed = true) }) }
        change(s.key, r)
    }
}

/** 背景解析的結果。tokens 不為 null 時，下載期間要讓播放器活著以持續取得授權。 */
class Capture(val title: String, val best: Scent, val subs: List<SubRef>, val tokens: Tokens?, val close: () -> Unit)

/** 背景網頁的程序被系統收走（記憶體不足、WebView 更新），重開就好。 */
class WebGone : java.io.IOException("背景網頁被系統關閉")

/**
 * 看不見的播放器：在只屬於本 App 的虛擬螢幕上開網頁，等同桌面版的隱形視窗。
 * 遇到人工驗證就停下來交給使用者，不嘗試代為通過。
 */
class HiddenPlayer(private val app: Context, private val rules: Rules) {
    /** step：給使用者看的目前步驟；log：詳細紀錄。 */
    suspend fun capture(url: String, rule: Rule, log: (String) -> Unit, step: (String) -> Unit): Capture {
        var made: Capture? = null   // 取消的瞬間剛好解析完，結果會被丟掉，要記得關播放器
        try { return withContext(Dispatchers.Main) { open(url, rule, log, step).also { made = it } } } catch (e: CancellationException) { made?.close?.invoke(); throw e }
    }
    private suspend fun open(url: String, rule: Rule, log: (String) -> Unit, step: (String) -> Unit): Capture {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val nose = Nose(rules, scope).apply { page = url }; val tokens = if (rule.tokenSession) Tokens() else null
        val trusted = java.util.concurrent.ConcurrentHashMap.newKeySet<String>()   // 正片播放框架載入的媒體
        var says = ""; var saidAt = 0L   // 播放器框架裡只有文字，沒有影片
        val refused = java.util.concurrent.ConcurrentHashMap<String, Int>()   // 連網頁自己都拿不到的媒體
        val ears = object : WebEars {
            fun trust(frame: String, media: String) { val u = frame.toHttpUrlOrNull() ?: return; if (rule.playerHost?.containsMatchIn(u.host) == true && u.encodedPath !in rule.excludePaths) trusted += Classify.key(media) }
            override fun request(url: String, headers: Map<String, String>) { tokens?.observe(url); headers.entries.firstOrNull { it.key.equals("Referer", true) }?.let { trust(it.value, url) }; nose.request(url, headers) }
            override fun report(o: JSONObject) { val u = o.optString("url"); tokens?.observe(u)
                if (o.optString("t") == "token") { if (u.toHttpUrlOrNull()?.encodedPath == rule.tokenApi) tokens?.renewed(o.optString("body")) }
                else if (o.optString("t") == "say") { val f = u.toHttpUrlOrNull(); if (f != null && rule.playerHost?.containsMatchIn(f.host) == true && f.encodedPath !in rule.excludePaths) { says = o.optString("why").replace(Regex("\\s+"), " ").take(120); saidAt = SystemClock.elapsedRealtime() } } else { trust(o.optString("page"), u); nose.report(o) } }
        }
        val reader = ImageReader.newInstance(W, H, ImageFormat.PRIVATE, 2).apply { setOnImageAvailableListener({ runCatching { it.acquireLatestImage()?.close() } }, android.os.Handler(app.mainLooper)) }
        val display = app.getSystemService(DisplayManager::class.java).createVirtualDisplay("VidNom", W, H, 320, reader.surface,
            DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY or DisplayManager.VIRTUAL_DISPLAY_FLAG_PRESENTATION)
        lateinit var web: WebView
        var gone = false; var began = false; var checked = false; var checkAt = 0L; var broken: String? = null
        val stage = object : Presentation(app, display.display) {
            override fun onCreate(b: Bundle?) { super.onCreate(b); web = WebView(context); setContentView(web, ViewGroup.LayoutParams(-1, -1)) } }
        val close = { android.os.Handler(app.mainLooper).post { tokens?.closed = true; scope.cancel(); runCatching { web.stopLoading(); web.destroy() }; runCatching { stage.dismiss() }; runCatching { display.release(); reader.close() } }; Unit }
        try {
            stage.show()
            setUpWeb(web, ears, keep = true)
            web.webChromeClient = object : WebChromeClient() { override fun onCreateWindow(v: WebView, d: Boolean, g: Boolean, m: Message) = false }   // 擋彈出廣告
            web.webViewClient = object : WebViewClient() {
                override fun onPageStarted(v: WebView, u: String, f: android.graphics.Bitmap?) { began = true; checked = false }
                override fun shouldInterceptRequest(v: WebView, r: WebResourceRequest): WebResourceResponse? { ears.request(r.url.toString(), r.requestHeaders); return null }
                override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest): Boolean = r.isForMainFrame && (r.url.scheme !in setOf("http", "https") || (r.hasGesture() && r.url.host?.removePrefix("www.") != Uri.parse(url).host?.removePrefix("www.")))   // 點播放卻被帶去別站的是廣告
                override fun onRenderProcessGone(v: WebView, d: RenderProcessGoneDetail): Boolean { gone = true; tokens?.closed = true; return true }
                override fun onReceivedError(v: WebView, r: WebResourceRequest, e: WebResourceError) { if (r.isForMainFrame) broken = e.description.toString() }
                override fun onReceivedHttpError(v: WebView, r: WebResourceRequest, e: WebResourceResponse) { if (r.isForMainFrame) { if (e.responseHeaders.orEmpty().any { (k, x) -> k.equals("cf-mitigated", true) && x == "challenge" }) checked = true else if (e.statusCode == 404 || e.statusCode == 410) broken = "HTTP ${e.statusCode}" } else if (e.statusCode in 400..499 && Classify.media(r.url.toString()) != null) refused[Classify.key(r.url.toString())] = e.statusCode }
            }
            log("在背景打開網頁…"); step("正在打開網頁"); web.loadUrl(url)
            val start = SystemClock.elapsedRealtime(); var firstAt = 0L; var clicked = SystemClock.elapsedRealtime(); var tries = 0; var wait = 4000L; var stuck = 0; var again = false
            fun usable() = nose.found.value.filter { !it.drm && !it.live && !it.ad && !it.branch && (it.seconds == 0.0 || it.seconds >= 30) && (rule.playerHost == null || it.key in trusted) && it.type != MediaType.AUDIO }
            while (true) {
                delay(500); val now = SystemClock.elapsedRealtime()
                val title = web.title
                if (gone || !began && broken == null && now - start > 20_000) throw WebGone()   // 程序被收掉，或一直沒開始載入
                if (checked || Classify.isChallenge(title)) {   // 有些檢查幾秒內會自己通過；過不了才請使用者處理
                    if (checkAt == 0L) { checkAt = now; log("網站正在確認連線…"); step("網站正在確認連線") }
                    if (now - checkAt > 10_000) throw NeedVerify(url); continue }
                checkAt = 0L
                broken?.let { log("網頁打不開：$it"); throw Trouble(if (it.startsWith("HTTP")) "這個網頁已經不存在了" else "網頁打不開，請檢查網路或網址") }
                val ok = usable()
                val ready = if (tokens != null) ok.any { s -> tokens.has(s.url.toHttpUrlOrNull()?.host.orEmpty()) } || (ok.isNotEmpty() && now - start > 25_000) else ok.isNotEmpty()
                if (ready) { if (firstAt == 0L) { firstAt = now; log("找到影片了，正在看有哪些畫質…"); step("找到影片了，正在看畫質") }; val waited = now - firstAt - rule.collectSeconds * 1000L
                    if (waited >= 0 && ok.any { it.probed } && (waited > 15_000 || ok.all { it.probed })) break; continue }   // 網路慢時高畫質清單比較晚讀完，太早選會拿到預覽片
                if (says.isNotEmpty() && now - saidAt > 8000) { log("播放器只顯示文字：$says"); throw Trouble("來源沒有這支影片的檔案。網站的播放器寫著：「$says」") }
                if (now - start > rule.timeoutSeconds * 1000L || tries >= rule.attempts && now - clicked > 25_000) { val l = nose.found.value
                    log("等了 ${(now - start) / 1000} 秒沒找到。播放器：${web.js(Scripts.PLAYERS)}。頁面：「$title」 ${web.url}；聞到 ${l.size} 個，廣告 ${l.count { it.ad }}、不在正片播放器 ${if (rule.playerHost == null) 0 else l.count { it.key !in trusted }}、太短 ${l.count { it.seconds > 0 && it.seconds < 30 }}") 
                    throw Trouble(if (nose.found.value.any { it.drm }) "這支影片有版權保護，無法下載" else "在這一頁沒聞到影片，打開網頁自己播放看看", trySniff = true) }
                if (now - clicked >= wait && tries < rule.attempts) {
                    clicked = now;                     (web.js(Scripts.findPlay(rule.playSelectors, press = stuck >= 2)) as? JSONObject)?.let { val how = it.optString("how"); tries++; tap(web, it.optDouble("x"), it.optDouble("y"))
                        val cover = it.optString("cover"); log("按下播放（$how${if (cover.isEmpty()) "" else "，被 $cover 蓋住"}），第 $tries 次"); step("正在找影片，按了 $tries 次播放")
                        // 播放鍵消失、換成播放器框架，表示正在載入；太快再按會打斷它
                        if (how == "IFRAME" || how == "VIDEO") { wait = 8000; stuck = 0 } else { wait = 4000; stuck++ } }
                    if (stuck >= 4 && !again) { again = true; stuck = 0; tries = 0; log("播放鍵沒有反應，重新載入網頁"); web.reload() }
                }
            }
            if (usable().all { refused.containsKey(it.key) }) { val c = refused[usable().first().key]; log("網頁自己的播放器也拿不到影片（HTTP $c）"); throw Trouble("來源不給這支影片了（$c），網頁上也播不出來。換一支，或晚點再試") }
            val best = usable().filter { !refused.containsKey(it.key) }.maxWith(compareBy({ if (tokens != null && tokens.has(it.url.toHttpUrlOrNull()?.host.orEmpty())) 1 else 0 }, { it.heights.firstOrNull() ?: 0 }, { it.seconds }, { it.size }))
            val title = cleanTitleOf(web.js(Scripts.TITLE) as? String ?: "")
            val subs = nose.subs.value.filter { s -> runCatching { !Subs.isThumbnailTrack(withContext(Dispatchers.IO) { Http.text(tokens?.rewrite(s.url) ?: s.url, best.headers) }) }.getOrDefault(false) }
            log("最高畫質：${best.heights.firstOrNull()?.let { "${it}p" } ?: "未標示"}；字幕 ${subs.size} 個")
            if (tokens == null) close()
            return Capture(title, best, subs, tokens, close)
        } catch (e: Throwable) { close(); throw e }
    }
    private fun cleanTitleOf(t: String) = io.github.j7johnny.vidnom.core.link.cleanTitle(t, rules.labels)
    private fun tap(w: WebView, x: Double, y: Double) {
        val d = w.scale().toDouble(); val px = (x * d).toFloat(); val py = (y * d).toFloat(); val t = SystemClock.uptimeMillis()
        for ((a, dt) in listOf(MotionEvent.ACTION_DOWN to 0L, MotionEvent.ACTION_UP to 60L)) MotionEvent.obtain(t, t + dt, a, px, py, 0).also { w.dispatchTouchEvent(it); it.recycle() }
    }
    @Suppress("DEPRECATION") private fun WebView.scale() = scale
    private companion object { const val W = 1280; const val H = 800 }
}
