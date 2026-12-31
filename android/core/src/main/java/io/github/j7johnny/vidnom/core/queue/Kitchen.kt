package io.github.j7johnny.vidnom.core.queue

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.util.Log
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.engine.*
import io.github.j7johnny.vidnom.core.hls.*
import io.github.j7johnny.vidnom.core.link.*
import io.github.j7johnny.vidnom.core.store.*
import io.github.j7johnny.vidnom.core.web.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.io.File
import java.io.IOException
import io.github.j7johnny.vidnom.core.Job
import kotlinx.coroutines.Job as Task

/** 下載佇列。所有畫面、通知、服務都只看這裡的狀態。 */
class Kitchen(private val app: Context, val edition: Edition) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val store = Store(app); private val exporter = Exporter(app); private val mover = Mover(app, exporter)
    private val player = HiddenPlayer(app, edition.rules); private val stage = Semaphore(2)   // 背景網頁最多同時開兩個
    private val running = HashMap<Long, Task>(); private var opened = false

    private val _jobs = MutableStateFlow(store.jobs()); val jobs = _jobs.asStateFlow()
    private val _library = MutableStateFlow(store.library()); val library = _library.asStateFlow()
    private val _settings = MutableStateFlow(store.settings()); val settings = _settings.asStateFlow()
    /** 完成、需要幫忙等一次性事件，給通知用。 */
    private val _events = MutableSharedFlow<Job>(extraBufferCapacity = 16); val events = _events.asSharedFlow()
    /** 有工作要在背景做時呼叫，由 App 啟動前景服務。 */
    var onBusy: () -> Unit = {}

    private val cm = app.getSystemService(ConnectivityManager::class.java)
    private data class Net(val online: Boolean, val free: Boolean)
    @Volatile private var net = readNet()
    private fun readNet(c: NetworkCapabilities? = cm.getNetworkCapabilities(cm.activeNetwork)) = Net(c?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true, c?.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED) == true)
    val metered get() = net.online && !net.free

    init {
        cm.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
            override fun onCapabilitiesChanged(n: Network, c: NetworkCapabilities) = moved(readNet(c))
            override fun onLost(n: Network) = moved(Net(false, false))
        })
        // 進度每秒變很多次，只在停頓時與固定間隔寫檔
        scope.launch { _jobs.drop(1).conflate().collect { persist(); delay(1500) } }
        // 進度可以晚點存，狀態一變就要存，否則剛吃完就被系統關掉會重吃一次
        scope.launch { _jobs.map { l -> l.map { Triple(it.id, it.state, it.custom) } }.distinctUntilChanged().drop(1).collect { persist() } }
        scope.launch(Dispatchers.IO) { val gone = _library.value.filter { exporter.gone(it.uri) }.toSet(); if (gone.isNotEmpty()) setLibrary { l -> l.filterNot { it in gone } }
            val ids = _jobs.value.map { "${it.id}" }.toSet(); store.parts.listFiles()?.filter { it.name !in ids }?.forEach { it.deleteRecursively() } }
    }
    private fun moved(n: Net) { if (n == net) return; net = n; if (n.online) _jobs.value.filter { it.state.active && !allowed(it) }.forEach { stop(it.id, JobState.WAIT) }; pump() }
    private fun allowed(j: Job) = net.online && (net.free || !_settings.value.wifiOnly || j.cellular)
    fun waitText(j: Job) = when { !net.online -> "等網路恢復"; !allowed(j) -> "等 Wi-Fi，連上就自動開吃"; else -> "排隊中，同時最多吃 ${_settings.value.parallel} 支" }

    /** 使用者打開 App：接著吃上次沒吃完的。 */
    fun open() { opened = true; pump() }

    // ------------------------------------------------------------ 使用者的操作
    fun add(url: String, choice: Choice, title: String? = null, source: String? = null, media: MediaRef? = null, cellular: Boolean = false, name: String? = null) =
        addAll(listOf(Entry(url, title.orEmpty(), 0.0)), choice, source, media, cellular, name)
    fun addAll(list: List<Entry>, choice: Choice, source: String? = null, media: MediaRef? = null, cellular: Boolean = false, name: String? = null) {
        if (list.isEmpty()) return
        val base = maxOf(System.currentTimeMillis(), (_jobs.value.maxOfOrNull { it.id } ?: 0) + 1)
        val fresh = list.mapIndexed { i, e ->
            val host = e.url.toHttpUrlOrNull()?.host?.removePrefix("www.").orEmpty(); val src = source ?: edition.recognizer.siteOf(e.url) ?: host
            Job(base + i, e.url, e.title.ifBlank { "來自 ${if (src == "影片檔案") host else src} 的影片" }, src, choice, media = media, cellular = cellular, custom = name, seconds = e.seconds) }
        _jobs.update { fresh + it }
        opened = true; pump()
    }
    fun pause(id: Long) = stop(id, JobState.PAUSE)
    fun pauseAll(note: String = "") { _jobs.value.filter { it.state.active || it.state == JobState.WAIT }.forEach { stop(it.id, JobState.PAUSE, note) } }
    fun resume(id: Long, cellular: Boolean = false) { edit(id) { if (it.state.active || it.state == JobState.DONE) it else it.copy(state = JobState.WAIT, note = "", trySniff = false, short = 0, cellular = it.cellular || cellular) }; opened = true; pump() }
    /** 缺幾段也沒關係，把手上有的先存成影片。 */
    fun settle(id: Long) { edit(id) { it.copy(loose = true) }; resume(id) }
    fun rename(id: Long, name: String) = edit(id) { it.copy(custom = name.trim().ifEmpty { null }) }
    fun remove(id: Long) { val t = synchronized(running) { running.remove(id) }; _jobs.update { l -> l.filterNot { it.id == id } }; scope.launch(Dispatchers.IO) { t?.cancelAndJoin(); store.forget(id) }; pump() }
    fun clearDone() { val ids = _jobs.value.filter { it.state == JobState.DONE }.map { it.id }; _jobs.update { l -> l.filterNot { it.id in ids } }; scope.launch(Dispatchers.IO) { ids.forEach(store::forget) } }
    /** 使用者在內建瀏覽器通過驗證後，接著吃同一個網站的項目。 */
    fun verified(host: String) = _jobs.value.filter { it.state == JobState.VERIFY && it.url.toHttpUrlOrNull()?.host?.removePrefix("www.") == host.removePrefix("www.") }.onEach { resume(it.id) }.size
    fun log(id: Long) = store.readLog(id)
    fun set(f: (Settings) -> Settings) { _settings.update(f); store.save(_settings.value); pump() }
    fun forget(item: LibItem, file: Boolean) { setLibrary { l -> l - item }; if (file) scope.launch(Dispatchers.IO) { val s = mover.subs(item); exporter.delete(item.uri); s.forEach { exporter.delete(it) } } }

    /** 換個格式（或同樣格式）重新試。格式變了，之前吃到一半的就用不上。 */
    fun redo(id: Long, choice: Choice, name: String?) { scope.launch(Dispatchers.IO) {
        synchronized(running) { stopping[id] }?.join(); val j = _jobs.value.firstOrNull { it.id == id } ?: return@launch; if (j.state.active || j.state == JobState.DONE) return@launch
        val same = j.choice.kind == choice.kind && j.choice.height == choice.height && j.choice.audio == choice.audio
        if (!same) store.work(id).deleteRecursively()
        edit(id) { it.copy(choice = choice, custom = name?.trim()?.ifEmpty { null }, state = JobState.WAIT, note = "", trySniff = false, short = 0, loose = false, height = 0, pct = if (same) it.pct else 0f, done = if (same) it.done else 0, total = if (same) it.total else 0) }
        opened = true; pump() } }
    fun retryAll() = _jobs.value.filter { it.state == JobState.FAIL }.forEach { resume(it.id) }

    // ------------------------------------------------------------ 匯出與移動
    private val _transfer = MutableStateFlow<Transfer?>(null); val transfer = _transfer.asStateFlow()
    /** 匯出或移動結束時的一句話。 */
    private val _said = MutableSharedFlow<String>(replay = 0, extraBufferCapacity = 4); val said = _said.asSharedFlow()
    private var carrying: Task? = null
    fun cancelTransfer() { carrying?.cancel() }
    fun subsOf(v: LibItem) = mover.subs(v)
    /** 影片和字幕一起複製到資料夾；移動的話，確認新檔完整才刪掉原檔。 */
    fun transfer(items: List<LibItem>, tree: android.net.Uri, where: String, move: Boolean) {
        if (items.isEmpty()) return
        if (_transfer.value != null) { _said.tryEmit("還有檔案正在搬，等它結束再試"); return }
        val verb = if (move) "移動" else "匯出"; _transfer.value = Transfer(move, 1, items.size, items[0].title, 0)
        carrying = scope.launch(Dispatchers.IO) {
            var ok = 0; var texts = 0; var same = 0; var left = 0; val bad = mutableListOf<String>()
            try {
                items.forEachIndexed { i, v ->
                    if (mover.inside(v, tree)) { same++; return@forEachIndexed }
                    var done = 0L; fun show() { _transfer.value = Transfer(move, i + 1, items.size, v.title, if (v.size > 0) (done * 100 / v.size).toInt().coerceIn(0, 100) else 0) }; show()
                    try {
                        val subs = mover.subs(v); var shown = 0L; val new = mover.copy(v, subs, tree) { n -> done += n; if (done - shown > 4_000_000) { shown = done; show() } }
                        if (move) withContext(NonCancellable) {   // 先記住新位置再刪舊檔，中途被關掉也不會找不到
                            setLibrary { l -> l.map { if (it.uri == v.uri) new else it } }
                            val to = (listOf(v.uri) + subs).zip(listOf(new.uri) + new.subs.orEmpty()).toMap(); _jobs.update { l -> l.map { j -> if (j.outputs.any { it in to }) j.copy(outputs = j.outputs.map { to[it] ?: it }) else j } }; persist()
                            left += (listOf(v.uri) + subs).count { !exporter.delete(it) }
                        }
                        ok++; texts += subs.size
                    } catch (e: Trouble) { bad += e.message!! }
                }
                _said.emit(listOfNotNull(
                    if (ok > 0) "已$verb $ok 支影片${if (texts > 0) "和 $texts 個字幕檔" else ""}到「$where」" else null,
                    if (same > 0) "$same 支本來就在這個資料夾" else null, if (bad.isNotEmpty()) "${bad.size} 支沒有成功：${bad[0]}" else null, if (left > 0) "$left 個原檔刪不掉" else null).joinToString("；"))
            } catch (e: CancellationException) { _said.tryEmit("已停止$verb，完成了 $ok 支"); throw e }
            finally { _transfer.value = null }
        }
        onBusy()
    }
    private fun persist() = synchronized(store) { store.save(_jobs.value) }
    private fun setLibrary(f: (List<LibItem>) -> List<LibItem>) { _library.update(f); store.saveLibrary(_library.value) }

    /** 加入前先看有哪些畫質與字幕。 */
    suspend fun probe(j: Job): Probe {
        val m = j.media ?: return probe(j.url); return Probe(j.name, j.seconds, j.thumb, heights(m.url, m.type, m.headers), 0, m.subs.map { it.lang }.distinct())
    }
    private suspend fun heights(url: String, type: MediaType, headers: Map<String, String>): Map<Int, Long> { val t = if (type == MediaType.HLS) Http.text(url, headers) else ""
        return if (Hls.isMaster(t)) Hls.master(t, url).variants.filter { it.height > 0 }.associate { it.height to 0L } else emptyMap() }
    suspend fun probe(url: String): Probe {
        val rule = edition.rules.of(url.toHttpUrlOrNull()?.host.orEmpty())
        if (rule != null) return peek(url, rule).task.await().let { c -> Probe(c.title, c.best.seconds, null, c.best.heights.associateWith { 0L }, 0, c.subs.map { it.lang }.distinct()) }
        Classify.media(url)?.let { return Probe(url.toHttpUrlOrNull()?.pathSegments?.lastOrNull()?.substringBeforeLast('.').orEmpty(), 0.0, null, heights(url, it, emptyMap()), 0, emptyList()) }
        return engine().probe(url)
    }
    /** 一次背景解析。改格式時先看過的結果，開吃後直接接著用，不必再打開一次網頁。 */
    private inner class Peek(val url: String, rule: Rule) {
        private val lines = mutableListOf<String>(); private var now = ""; private var log: ((String) -> Unit)? = null; private var step: ((String) -> Unit)? = null
        private fun say(s: String) = synchronized(lines) { log?.invoke(s) ?: lines.add(s); Unit }
        private fun at(s: String) = synchronized(lines) { now = s; step?.invoke(s); Unit }
        fun listen(l: (String) -> Unit, s: (String) -> Unit) = synchronized(lines) { lines.forEach(l); lines.clear(); log = l; step = s; if (now.isNotEmpty()) s(now) }
        val task: Deferred<Capture> = scope.async {
            at("排隊中，前面還有網頁在找影片")
            stage.withPermit { try { player.capture(url, rule, ::say, ::at) } catch (e: WebGone) { say("背景網頁被系統關閉，重開一次"); player.capture(url, rule, ::say, ::at) } }.also { got = it } }
        @Volatile private var got: Capture? = null
        fun drop() { task.cancel(); task.invokeOnCompletion { got?.close?.invoke() } }
    }
    private var ahead: Peek? = null   // 加入面板正在看的那一支
    private fun peek(url: String, rule: Rule): Peek = synchronized(stage) { ahead?.takeIf { it.url == url && !(it.task.isCompleted && it.task.getCompletionExceptionOrNull() != null) } ?: run { ahead?.drop(); Peek(url, rule).also { ahead = it } } }
    /** 面板關掉了。稍等一下，因為可能正是按了開吃。 */
    fun unpeek(url: String) { val p = ahead?.takeIf { it.url == url } ?: return; scope.launch { delay(3000); synchronized(stage) { if (ahead === p) { ahead = null; p.drop() } } } }
    private suspend fun capture(url: String, rule: Rule, log: (String) -> Unit, step: (String) -> Unit): Capture {
        val p = synchronized(stage) { peek(url, rule).also { ahead = null } }; p.listen(log, step)
        return try { p.task.await() } catch (e: CancellationException) { p.drop(); throw e }
    }
    suspend fun playlist(url: String) = engine().playlist(url)
    private fun engine() = edition.engine ?: throw Trouble("這個版本不支援直接下載，請改用嗅探", trySniff = true)

    // ------------------------------------------------------------ 排程
    private fun edit(id: Long, f: (Job) -> Job) = _jobs.update { l -> l.map { if (it.id == id) f(it) else it } }
    private fun stop(id: Long, to: JobState, note: String = "") {
        val t = synchronized(running) { running.remove(id) }
        edit(id) { if (it.state.active || it.state == JobState.WAIT) it.copy(state = to, speed = 0, note = note) else it }
        // 等舊的真的停下來才讓下一個開始，避免同一個資料夾有兩個程式在寫
        if (t != null) scope.launch { t.cancelAndJoin(); pump() } else pump()
    }
    private val rushed = java.util.concurrent.ConcurrentHashMap.newKeySet<Long>()
    /** 不排隊，現在就吃這一支。 */
    fun rush(id: Long) { rushed += id; pump() }
    @Volatile private var stopping = HashMap<Long, Task>()
    private fun pump() {
        if (!opened) return
        var busy = false
        synchronized(running) {
            for (j in _jobs.value.sortedBy { it.id }) {
                if (j.state != JobState.WAIT || j.id in running || !allowed(j) || running.size >= _settings.value.parallel && j.id !in rushed) continue
                val before = stopping[j.id]
                running[j.id] = scope.launch(start = CoroutineStart.LAZY) { before?.join(); work(j.id) }
                stopping[j.id] = running[j.id]!!
                edit(j.id) { it.copy(state = JobState.PARSE, note = "") }
            }
            running.values.forEach { it.start() }
            busy = running.isNotEmpty() || _jobs.value.any { it.state == JobState.WAIT }
        }
        if (busy) onBusy()
    }

    private suspend fun work(id: Long) {
        val me = currentCoroutineContext()[Task]
        fun mine(f: (Job) -> Job) { if (me?.isActive == true) edit(id, f) }
        val log = { s: String -> store.log(id, s) }
        try {
            val j = _jobs.value.firstOrNull { it.id == id } ?: return
            log("── 開始：${j.url}（${j.choice.label}）")
            val made = cook(j, store.work(id), log, ::mine)
            currentCoroutineContext().ensureActive()
            mine { it.copy(state = JobState.DONE, pct = 100f, speed = 0, note = remarks.remove(id).orEmpty(), outputs = made) }
            log("完成"); store.work(id).deleteRecursively()
        } catch (e: CancellationException) { log("已停下，進度保留"); throw e }
        catch (e: Throwable) {
            log("停止：${e.message}\n${Log.getStackTraceString(e).take(3000)}")
            val say = when (e) { is Trouble -> e.message!!
                is DeadSource -> "圖床現在給的是小圖片，不是影片。有時過一陣子會恢復，晚點再試；一直這樣就換一支"
                is Gaps -> "還差 ${e.count} 段（約 ${Math.round(e.seconds)} 秒）來源暫時給不出來。晚點再補就好，已經吃下去的都還在"
                is HttpError -> if (e.code == 403 || e.code == 401) "網站拒絕了，可能要重新打開網頁" else if (e.code == 404 || e.code == 410) "影片網址失效了，請重新打開網頁" else "網站暫時出錯（${e.code}），稍後再試"
                is IOException -> if ("ENOSPC" in e.message.orEmpty()) "手機空間不足" else "網路斷了，已經吃下去的都還在"
                else -> "出了點問題：${e.javaClass.simpleName}" }
            mine { it.copy(state = if (e is NeedVerify) JobState.VERIFY else JobState.FAIL, speed = 0, note = say, short = (e as? Gaps)?.count ?: 0, trySniff = e is Trouble && e.trySniff || e is HttpError) }
        } finally {
            if (me?.isActive == true) {
                synchronized(running) { if (running[id] === me) running.remove(id) }
                _jobs.value.firstOrNull { it.id == id }?.let { _events.tryEmit(it) }; pump()
            }
        }
    }

    /** 吃完後要告訴使用者的事，例如哪幾段是用其他畫質補的。 */
    private val remarks = java.util.concurrent.ConcurrentHashMap<Long, String>()

    // ------------------------------------------------------------ 下載一支影片
    private suspend fun cook(j: Job, dir: File, log: (String) -> Unit, set: ((Job) -> Job) -> Unit): List<String> {
        val rule = if (j.media == null) edition.rules.of(j.url.toHttpUrlOrNull()?.host.orEmpty()) else null
        if (edition.recognizer.isBlocked(j.url)) throw Trouble("這個版本不支援這個網站")
        var title = j.title; var page = j.url
        val type = Classify.media(j.url)
        // 上次已經包好，只是沒存成功：直接存，不必重新下載
        val packed = File(dir, "packed")
        if (packed.exists()) { val t = packed.readText()
            if (t.substringBefore('\n') == "${j.choice.json()}" && dir.listFiles().orEmpty().any { it.nameWithoutExtension == "out" && it.length() > 0 }) {
                log("上次已經包好，直接存檔"); t.substringAfter('\n').takeIf { it.isNotEmpty() }?.let { remarks[j.id] = it }
                set { it.copy(state = JobState.PACK, speed = 0) }; return serve(j, dir, title, j.media?.page ?: page, log, set) }
            packed.delete() }
        when {
            j.media != null -> { page = j.media.page; media(j, j.media, null, dir, log, set) }
            rule != null -> {
                var tries = 0
                while (true) {
                    val cap = capture(j.url, rule, log) { s -> set { if (it.state == JobState.PARSE) it.copy(note = s) else it } }
                    try { title = cap.title; set { it.copy(title = cap.title, seconds = cap.best.seconds) }
                        media(j, MediaRef(cap.best.url, cap.best.type, j.url, cap.best.headers, cap.subs), cap.tokens, dir, log, set); break
                    } catch (e: Expired) { if (++tries >= 4) throw Trouble("網站的授權一直過期，按重試會從停下的地方接著吃"); log("授權停止更新，重新打開網頁接著吃（第 $tries 次）"); set { it.copy(state = JobState.PARSE, speed = 0) }
                    } finally { cap.close() }
                }
            }
            type != null -> { title = j.url.toHttpUrlOrNull()!!.pathSegments.last().substringBeforeLast('.').ifEmpty { j.title }; set { it.copy(title = title) }; media(j, MediaRef(j.url, type, j.url, emptyMap()), null, dir, log, set) }
            else -> engine().fetch(FetchTask(j.url, j.choice, dir), { t ->
                t.title?.let { title = it }
                set { it.copy(state = if (t.packing) JobState.PACK else JobState.EAT, pct = t.pct?.let { p -> maxOf(p, if (it.state == JobState.PARSE) 0f else it.pct) } ?: it.pct, done = if (t.done > 0) t.done else it.done, total = if (t.total > 0) t.total else it.total,
                    speed = if (t.packing) 0 else if (t.speed > 0) t.speed else it.speed, title = t.title ?: it.title, seconds = if (t.seconds > 0) t.seconds else it.seconds, thumb = t.thumb ?: it.thumb, height = if (t.height > 0) t.height else it.height) }
            }, log)
        }
        set { it.copy(state = JobState.PACK, speed = 0) }
        return serve(j, dir, title, page, log, set)
    }

    /** 不靠 yt-dlp 的下載：分段串流與單一檔案由核心自己處理，DASH 交給引擎。 */
    private suspend fun media(j: Job, m: MediaRef, tokens: Tokens?, dir: File, log: (String) -> Unit, set: ((Job) -> Job) -> Unit) {
        val rewrite: suspend (String) -> String = { tokens?.rewrite(it) ?: it }
        val h = HlsFetcher(m.headers, rewrite); val c = j.choice; val pace = Pace()
        fun gauge(from: Float, span: Float) = Gauge { done, total -> pace.at(done)?.let { sp -> val p = if (total > 0) from + span * done / total else from
            set { it.copy(state = JobState.EAT, pct = p.coerceIn(0f, 99f), done = done, total = total, speed = sp, note = if (it.state == JobState.PARSE) "" else it.note) } } }
        set { it.copy(note = "正在檢查影片檔") }
        remarks.remove(j.id)
        fun step(t: String) = set { it.copy(note = t, speed = 0) }
        fun fixed(f: HlsFetcher) { f.repairs?.say()?.takeIf { it.isNotEmpty() }?.let { log(it); remarks.merge(j.id, it) { a, b -> if (a == b) a else "$a；$b" } } }
        var subs = m.subs; var video: File? = null; var audio: File? = null
        when (m.type) {
            MediaType.HLS -> {
                val text = Http.retry { Http.text(rewrite(m.url), m.headers) }
                if (Hls.isMaster(text)) {
                    val master = Hls.master(text, m.url); if (master.drm) throw Trouble("這支影片有版權保護，無法下載")
                    val want = if (c.kind == Kind.AUDIO) master.pick(1) else master.pick(c.height)
                    // 選的畫質檔案壞了，就由近到遠換其他畫質；字幕不需要影片檔
                    val order = listOf(want) + (master.variants - want).sortedWith(compareBy({ it.height > want.height }, { kotlin.math.abs(it.height - want.height) }))
                    val v = if (c.kind == Kind.SUBS) want else order.firstNotNullOfOrNull { x ->
                        try { h.check(h.load(x.url)); x } catch (e: IOException) { if (e !is DeadSource && !(e is HttpError && e.code in 400..499)) throw e; log("${x.height}p 的檔案壞了（${(e as? DeadSource)?.what ?: e.message}）"); null } } ?: throw DeadSource("所有畫質")
                    val sound = master.audioFor(v)
                    subs = subs + master.subsFor(v).map { SubRef(it.url!!, it.lang) }
                    log("選擇 ${v.height}p（共 ${master.variants.size} 種畫質）"); if (c.kind == Kind.VIDEO) set { it.copy(height = v.height) }
                    if (c.kind != Kind.SUBS) {
                        val soundOnly = c.kind == Kind.AUDIO && sound != null
                        if (!soundOnly) { video = h.fetch(h.load(v.url), File(dir, "v${v.height}"), gauge(0f, if (sound == null) 97f else 87f), (order - v).map { Donor(it.height, it.url) }, j.loose, log, ::step); fixed(h) }
                        if (sound != null) { audio = h.fetch(h.load(sound.url!!), File(dir, "a"), gauge(if (soundOnly) 0f else 87f, if (soundOnly) 97f else 10f), loose = j.loose, log = log, step = ::step); fixed(h) }
                    }
                } else if (c.kind != Kind.SUBS) { video = h.fetch(h.load(m.url).also { h.check(it) }, File(dir, "v"), gauge(0f, 97f), loose = j.loose, log = log, step = ::step); fixed(h) }
            }
            MediaType.DASH -> { engine().fetch(FetchTask(m.url, c.copy(subMode = SubMode.NONE), dir, m.headers, Http.cookies(m.url)), { t -> set { it.copy(state = if (t.packing) JobState.PACK else JobState.EAT, pct = t.pct ?: it.pct, done = t.done, total = t.total, speed = t.speed, height = if (t.height > 0) t.height else it.height) } }, log) }
            else -> if (c.kind != Kind.SUBS) video = File(dir, "source." + (m.url.toHttpUrlOrNull()?.pathSegments?.last()?.substringAfterLast('.', "")?.lowercase()?.takeIf { it in setOf("mp4", "webm", "mkv", "mov", "m4v", "flv", "mp3", "m4a", "ogg", "opus", "wav", "flac") } ?: "mp4"))
                .also { FileFetcher.fetch(m.url, m.headers, it, rewrite, gauge(0f, 97f)) }
        }
        val texts = if (c.kind == Kind.AUDIO || c.kind == Kind.VIDEO && c.subMode == SubMode.NONE) emptyList() else pickSubs(subs, c.langs).mapNotNull { s ->
            try { val t = h.text(s.url); if (Subs.isThumbnailTrack(t)) null else File(dir, "sub.${s.lang.filter { it.isLetterOrDigit() || it == '-' }.ifEmpty { "und" }}.srt").also { it.writeText(if (s.ext == "srt") t else Subs.toSrt(t)) }.takeIf { it.length() > 0 }?.let { it to s.lang } }
            catch (e: IOException) { log("字幕 ${s.lang} 抓不到：${e.message}"); null } }
        if (c.kind == Kind.SUBS) { if (texts.isEmpty()) throw Trouble("這支影片沒有可單獨下載的字幕"); return }
        if (m.type == MediaType.DASH) return
        set { it.copy(state = JobState.PACK, speed = 0) }
        val main = video ?: audio!!
        if (c.kind == Kind.AUDIO) edition.packer.toAudio(audio ?: main, File(dir, "out.${c.audio}"), log)
        else if (m.type == MediaType.AUDIO) main.renameTo(File(dir, "out.${main.extension}"))
        else {
            val embed = if (c.subMode == SubMode.EMBED) texts else emptyList(); val out = File(dir, "out.mp4")
            if (main.extension == "mp4" && embed.isEmpty()) main.renameTo(out)
            else try { edition.packer.pack(main, audio, embed, out, log) }
            catch (e: Trouble) { out.delete(); if (main.extension == "m3u8") throw e; log("無法轉成 MP4，保留原本格式"); main.renameTo(File(dir, "out.${main.extension}")) }   // 例如 webm 的編碼放不進 mp4
            if (embed.isNotEmpty()) embed.forEach { it.first.delete() }
        }
        // 包好了就不再需要分段；先刪掉，大影片才不會同時占三份空間
        if (listOfNotNull(video, audio).any { it.extension == "m3u8" }) { File(dir, "packed").writeText("${c.json()}\n${remarks[j.id].orEmpty()}"); dir.listFiles()?.forEach { if (it.isDirectory) it.deleteRecursively() } }
    }
    private fun pickSubs(l: List<SubRef>, langs: String): List<SubRef> {
        val want = langs.split(','); val all = l.distinctBy { it.url }.groupBy { it.lang }.flatMap { (k, v) -> v.mapIndexed { i, s -> if (i == 0) s else s.copy(lang = "$k-${i + 1}") } }
        return all.filter { s -> s.lang.startsWith("und") || want.any { s.lang.startsWith(it, true) } }.ifEmpty { all.take(1) }
    }

    /** 檢查成品、用正式名稱存到下載資料夾、加入片庫。 */
    private suspend fun serve(j: Job, dir: File, title: String, page: String, log: (String) -> Unit, set: ((Job) -> Job) -> Unit): List<String> = withContext(Dispatchers.IO) {
        val now = _jobs.value.firstOrNull { it.id == j.id } ?: j   // 下載途中可能改過名
        val base = safeName(now.custom ?: title); val out = dir.listFiles().orEmpty().filter { it.isFile && it.length() > 0 }
        val media = out.filter { it.extension in setOf("mp4", "mkv", "webm", "mov", "m4v", "flv", "mp3", "m4a", "ogg", "opus", "wav", "flac") && it.nameWithoutExtension == "out" }.maxByOrNull { it.length() }
        val subs = out.filter { it.extension == "srt" }.takeIf { j.choice.kind == Kind.SUBS || j.choice.subMode == SubMode.SEPARATE }.orEmpty()
        if (media == null && j.choice.kind != Kind.SUBS || media == null && subs.isEmpty()) throw Trouble("沒有產生檔案，請看紀錄")
        val uris = mutableListOf<String>(); val folder = _settings.value.folder
        if (media != null) {
            val (h, sec, hasVideo) = runCatching { exporter.inspect(media) }.getOrElse { log("手機無法讀取這個檔案的資訊：${it.message}"); Triple(0, 0.0, media.extension != "mp4") }
            if (j.choice.kind == Kind.VIDEO && !hasVideo && j.media?.type != MediaType.AUDIO) throw Trouble("下載到的檔案裡沒有影像，未存檔")
            log("檢查通過：${h}p，${clock(sec)}，${sizeText(media.length())}")
            val size = media.length(); val u = exporter.save(media, base, folder).toString(); uris += u
            // 系統可能把重複的檔名改成「名稱 (1)」；字幕要跟著改，播放器才對得起來
            val real = mover.name(u)?.substringBeforeLast('.') ?: base
            try { subs.forEach { f -> uris += exporter.save(f, "$real.${f.nameWithoutExtension.substringAfterLast('.')}", folder).toString() } } catch (e: Throwable) { withContext(NonCancellable) { uris.forEach { exporter.delete(it) } }; throw e }
            val label = if (hasVideo) (if (h >= 2160) "4K" else "${h}p") else media.extension.uppercase()
            set { it.copy(height = h, seconds = sec, total = size, done = size) }
            setLibrary { l -> listOf(LibItem(u, now.custom ?: title, j.source, label, Exporter.mimeOf(media.extension), size, sec, page, System.currentTimeMillis(), uris.drop(1))) + l }
        } else subs.forEach { f -> uris += exporter.save(f, "$base.${f.nameWithoutExtension.substringAfterLast('.')}", folder).toString() }
        uris
    }

    /** 平滑速度，並限制畫面更新頻率。 */
    private class Pace { private var t = 0L; private var b = -1L; private var v = 0.0
        @Synchronized fun at(done: Long): Long? { val n = System.nanoTime(); if (b < 0 || done < b) { t = n; b = done; return 0 }
            val s = (n - t) / 1e9; if (s < 0.4) return null; val x = (done - b) / s; v = if (v == 0.0) x else v * 0.7 + x * 0.3; t = n; b = done; return v.toLong() } }
}
