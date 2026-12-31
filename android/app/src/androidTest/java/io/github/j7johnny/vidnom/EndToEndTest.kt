package io.github.j7johnny.vidnom

import android.content.Context
import android.content.ContextWrapper
import android.media.MediaExtractor
import android.media.MediaFormat
import android.net.Uri
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.Job
import io.github.j7johnny.vidnom.core.engine.Edition
import io.github.j7johnny.vidnom.core.link.Rules
import io.github.j7johnny.vidnom.core.queue.Kitchen
import io.github.j7johnny.vidnom.full.FfmpegPacker
import io.github.j7johnny.vidnom.full.YtDlp
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.net.URL

/** 需要先執行 tools/test_server.py，並以 adb reverse tcp:8099 tcp:8099 轉接。 */
@RunWith(AndroidJUnit4::class)
class EndToEndTest {
    private val app = InstrumentationRegistry.getInstrumentation().targetContext.applicationContext
    private val box0 = "e2e/${System.nanoTime()}"   // 每一項測試用自己的資料，不會接到上一項沒做完的工作
    @org.junit.After fun clean() { k.jobs.value.forEach { k.remove(it.id) }; Thread.sleep(300); box.filesDir.deleteRecursively(); box.getExternalFilesDir(null).deleteRecursively() }
    private val box = object : ContextWrapper(app) {   // 與正式資料分開
        override fun getFilesDir() = File(super.getFilesDir(), box0).apply { mkdirs() }
        override fun getExternalFilesDir(t: String?) = File(super.getExternalFilesDir(t), box0).apply { mkdirs() }
    }
    private val rules = """{"_generic":{"label":"通用","ad_hosts":[],"player_frame_host":null,"play_selectors":[".play-button","video"],"max_play_attempts":6,"collect_seconds":3,"timeout_seconds":40},
        "tok":{"label":"授權站","hosts":["127.0.0.1"],"strategy":"token-session","token_api_path":"/api/token/generate"},"play":{"label":"播放站","hosts":["localhost"],"player_frame_host":"^localhost$"}}"""
    private val yt = YtDlp(app)
    private val k = Kitchen(box, Edition("測試", "", yt, FfmpegPacker(app, yt), Rules(rules), "{}")).also { x -> x.set { it.copy(wifiOnly = false) } }
    private val web = "http://10.0.2.2:8099"
    private fun ref(p: String, t: MediaType = MediaType.HLS, subs: List<SubRef> = emptyList()) = MediaRef("$web$p", t, "$web/watch", mapOf("Referer" to "$web/watch"), subs)
    private fun knob(q: String) { URL("$web/set?$q").readText() }

    private fun eat(url: String, c: Choice, m: MediaRef? = null, name: String, sec: Long = 60): Job = runBlocking {
        k.add(url, c, name, media = m); val id = k.jobs.value[0].id; stopped(id, sec) }
    private suspend fun stopped(id: Long, sec: Long = 60) = withTimeoutOrNull(sec * 1000) { k.jobs.first { l -> l.first { it.id == id }.state.let { it == JobState.DONE || it.needsHelp } } .first { it.id == id } } ?: throw AssertionError("逾時：${k.jobs.value.first { it.id == id }}\n${k.log(id)}")
    private fun ok(j: Job, h: Int?, sec: Double = 40.0, audio: Boolean = true) {
        assertEquals("${j.note}\n${k.log(j.id)}", JobState.DONE, j.state)
        val x = MediaExtractor(); x.setDataSource(app, Uri.parse(j.outputs[0]), null); val t = (0 until x.trackCount).map(x::getTrackFormat)
        val v = t.firstOrNull { it.getString(MediaFormat.KEY_MIME)!!.startsWith("video") }
        if (h == null) assertNull(v) else assertEquals(h, v!!.getInteger(MediaFormat.KEY_HEIGHT))
        if (audio) assertTrue("少了聲音", t.any { it.getString(MediaFormat.KEY_MIME)!!.startsWith("audio") })
        assertEquals(sec, t.maxOf { it.getLong(MediaFormat.KEY_DURATION) } / 1e6, 1.0)
        // 頭、中、尾都讀得到畫面資料
        if (v != null) { x.selectTrack(t.indexOf(v)); val b = java.nio.ByteBuffer.allocate(4_000_000); for (at in listOf(0.0, sec / 2, sec - 3)) { x.seekTo((at * 1e6).toLong(), MediaExtractor.SEEK_TO_CLOSEST_SYNC); assertTrue("第 $at 秒沒有畫面", x.readSampleData(b, 0) > 0); assertEquals(at, x.sampleTime / 1e6, 3.0) } }
        x.release()
    }
    private fun text(uri: String) = app.contentResolver.openInputStream(Uri.parse(uri))!!.use { it.readBytes().decodeToString() }
    private val none = Choice(subMode = SubMode.NONE)

    @Test fun 加密分段_選最高畫質() = ok(eat("$web/watch", none, ref("/aes/master.m3u8"), "e2e aes"), 720)
    @Test fun 圖片前綴_限制畫質() = ok(eat("$web/watch", none.copy(height = 480), ref("/png/master.m3u8"), "e2e png"), 360)
    @Test fun 分離音軌_字幕分開存() { val j = eat("$web/watch", Choice(), ref("/fmp4/master.m3u8"), "e2e 分離音軌"); ok(j, 720); assertEquals(2, j.outputs.size)
        assertEquals("1\n00:00:01,000 --> 00:00:05,000\n你好，片片獸\n\n2\n00:00:21,000 --> 00:00:25,000\n第二段字幕\n\n", text(j.outputs[1])) }
    @Test fun 字幕放進影片() { val j = eat("$web/watch", Choice(subMode = SubMode.EMBED), ref("/aes/master.m3u8", subs = listOf(SubRef("$web/s1.vtt", "zh"))), "e2e 內嵌"); ok(j, 720); assertEquals(1, j.outputs.size)
        val x = MediaExtractor(); x.setDataSource(app, Uri.parse(j.outputs[0]), null); assertTrue((0 until x.trackCount).any { x.getTrackFormat(it).getString(MediaFormat.KEY_MIME)!!.contains("3gpp") }); x.release() }
    @Test fun 只要字幕() { val j = eat("$web/watch", Choice(Kind.SUBS), ref("/fmp4/master.m3u8"), "e2e 只要字幕"); assertEquals(k.log(j.id), JobState.DONE, j.state); assertTrue("片片獸" in text(j.outputs.single())) }
    @Test fun 音樂mp3() = ok(eat("$web/watch", Choice(Kind.AUDIO, audio = "mp3"), ref("/aes/master.m3u8"), "e2e mp3"), null)
    @Test fun 音樂m4a_只抓音軌() = ok(eat("$web/watch", Choice(Kind.AUDIO, audio = "m4a"), ref("/fmp4/master.m3u8"), "e2e m4a"), null)
    @Test fun 單一檔案() = ok(eat("$web/360.mp4", none, null, "e2e file"), 360)
    @Test fun 版權保護要拒絕() { val j = eat("$web/watch", none, ref("/drm.m3u8"), "e2e drm"); assertEquals(JobState.FAIL, j.state); assertTrue(j.note, "版權保護" in j.note) }
    @Test fun 網址失效要說明() { val j = eat("$web/watch", none, ref("/nothing.m3u8"), "e2e 404"); assertEquals(JobState.FAIL, j.state); assertTrue(j.note, "失效" in j.note); assertTrue(j.trySniff) }

    @Test fun 暫停後接著吃() = runBlocking {
        knob("slow=1.2"); try {
            k.add("$web/watch", none, "e2e 續傳", media = ref("/aes/master.m3u8")); val id = k.jobs.value[0].id
            val dir = File(box.getExternalFilesDir(null), "parts/$id/v720"); fun have() = dir.listFiles().orEmpty().filter { it.extension == "ts" }.associate { it.name to it.lastModified() }
            withTimeout(20_000) { while (have().size < 6) delay(50) }
            k.pause(id); delay(1500); val before = have(); assertEquals(JobState.PAUSE, k.jobs.value.first { it.id == id }.state); delay(1500); assertEquals("暫停後還在下載", before, have()); assertTrue(before.size < 20)
            k.resume(id); withTimeout(20_000) { while (have().size <= before.size) delay(50) }; assertTrue("重新下載了舊的分段", have().entries.containsAll(before.entries))
            ok(stopped(id), 720) } finally { knob("slow=0") } }

    @Test fun 背景解析_點播放才出現的影片() = ok(eat("http://localhost:8099/watch", none, null, "e2e sniff", 80), 720)
    @Test fun 背景解析_短效授權要持續更新() { knob("slow=3"); try { val j = eat("http://127.0.0.1:8099/token-page", none, null, "e2e token", 100); ok(j, 720); assertEquals("短效授權影片 - Demo", j.title) } finally { knob("slow=0") } }
    @Test fun 人工驗證_交給使用者後接續() = runBlocking {
        knob("verified=0"); val j = eat("http://127.0.0.1:8099/check-page", none, null, "e2e 驗證", 50); assertEquals(k.log(j.id), JobState.VERIFY, j.state)
        knob("verified=1"); assertEquals(1, k.verified("127.0.0.1")); ok(stopped(j.id, 80), 720) }

    private fun hits() = org.json.JSONObject(URL("$web/set").readText()).getInt("hits")
    /** 讓網頁程序當掉，等同手機記憶體不足時系統收掉它。 */
    private fun crashWeb() { val i = InstrumentationRegistry.getInstrumentation(); val gone = java.util.concurrent.CountDownLatch(1)
        repeat(4) { if (gone.count == 0L) return; i.runOnMainSync { val w = android.webkit.WebView(app)
            w.webViewClient = object : android.webkit.WebViewClient() { override fun onRenderProcessGone(v: android.webkit.WebView, d: android.webkit.RenderProcessGoneDetail): Boolean { v.destroy(); gone.countDown(); return true } }; w.loadUrl("chrome://crash") }
            gone.await(4, java.util.concurrent.TimeUnit.SECONDS) }
        assertEquals("網頁程序沒有被關掉", 0L, gone.count) }
    private suspend fun until(sec: Int = 30, ok: () -> Boolean) = withTimeout(sec * 1000L) { while (!ok()) delay(50) }

    private fun fails(url: String, m: MediaRef?, word: String, within: Double) { val t = System.currentTimeMillis(); val j = eat(url, none, m, "e2e 壞源"); assertEquals(k.log(j.id), JobState.FAIL, j.state); assertTrue(j.note, word in j.note); assertTrue("太慢", System.currentTimeMillis() - t < within * 1000) }
    @Test fun 壞源_只剩佔位圖() = fails("$web/watch", ref("/dead.m3u8"), "不是影片", 12.0)
    @Test fun 壞源_網頁自己也拿不到() = fails("http://localhost:8099/refused", null, "網頁上也播不出來", 15.0)
    @Test fun 壞源_播放器說還沒上傳() = fails("http://localhost:8099/uploading", null, "Video uploading", 20.0)
    /** 用手機自己的解碼器從頭播到尾，回傳播出的畫面時間（秒）。 */
    private fun playAll(uri: String): List<Double> { val x = MediaExtractor(); x.setDataSource(app, Uri.parse(uri), null); val i = (0 until x.trackCount).first { x.getTrackFormat(it).getString(MediaFormat.KEY_MIME)!!.startsWith("video") }
        x.selectTrack(i); val f = x.getTrackFormat(i); val c = android.media.MediaCodec.createDecoderByType(f.getString(MediaFormat.KEY_MIME)!!); c.configure(f, null, null, 0); c.start()
        val out = ArrayList<Double>(); val info = android.media.MediaCodec.BufferInfo(); var fed = false; val stop = System.currentTimeMillis() + 40_000
        while (System.currentTimeMillis() < stop) {
            if (!fed) { val b = c.dequeueInputBuffer(2000); if (b >= 0) { val n = x.readSampleData(c.getInputBuffer(b)!!, 0); if (n < 0) { c.queueInputBuffer(b, 0, 0, 0, 4); fed = true } else { c.queueInputBuffer(b, 0, n, x.sampleTime, 0); x.advance() } } }
            val o = c.dequeueOutputBuffer(info, 2000); if (o >= 0) { if (info.size > 0) out += info.presentationTimeUs / 1e6; c.releaseOutputBuffer(o, false); if (info.flags and 4 != 0) break }
        }
        c.release(); x.release(); return out }
    @Test fun 壞幾段_用其他畫質補上() { val j = eat("$web/watch", none, ref("/patch.m3u8"), "e2e patch"); ok(j, 720); assertTrue(j.note, "2 段拿不到，已用 360p 補上" in j.note)
        val t = playAll(j.outputs[0]).sorted(); assertTrue("只播出 ${t.size} 格", t.size > 900); assertTrue("中間有停頓", t.zipWithNext().all { (a, b) -> b - a < 0.2 }) }
    @Test fun 少一段_保留進度或先存檔() { val f = eat("$web/watch", none, ref("/hole.m3u8"), "e2e hole", 90); assertEquals(JobState.FAIL, f.state); assertEquals(1, f.short); assertTrue(f.note, "還差 1 段（約 2 秒）" in f.note)
        assertEquals("其他段要留著", 19, File(box.getExternalFilesDir(null), "parts/${f.id}/v720").listFiles()!!.count { it.extension == "ts" })
        k.settle(f.id); val j = runBlocking { k.jobs.first { l -> l.first { it.id == f.id }.state.active }; stopped(f.id, 90) }; ok(j, 720); assertTrue(j.note, "少了 2 秒，播到 0:14" in j.note)
        val t = playAll(j.outputs[0]).sorted(); val gaps = t.zipWithNext().filter { (a, b) -> b - a > 0.2 }; assertEquals("$gaps", 1, gaps.size); assertEquals(2.0, gaps[0].second - gaps[0].first, 0.2) }
    @Test fun 存檔失敗後重試不必重新下載() { k.set { it.copy(folder = "content://com.android.externalstorage.documents/tree/primary%3ANoSuchFolder") }
        val j = eat("$web/watch", none, ref("/patch.m3u8"), "e2e packed"); assertEquals(JobState.FAIL, j.state)
        assertEquals("分段應該已經刪掉", 0, File(box.getExternalFilesDir(null), "parts/${j.id}").listFiles()!!.count { it.isDirectory })
        k.set { it.copy(folder = null) }; k.resume(j.id); val r = runBlocking { k.jobs.first { l -> l.first { it.id == j.id }.state.active }; stopped(j.id) }; ok(r, 720); assertTrue("直接存檔" in k.log(j.id)); assertTrue(r.note, "已用 360p 補上" in r.note) }
    @Test fun 失敗後換格式再試() { k.set { it.copy(folder = "content://com.android.externalstorage.documents/tree/primary%3ANoSuchFolder") }
        val j = eat("$web/watch", none, ref("/aes/master.m3u8"), "e2e redo"); assertEquals(JobState.FAIL, j.state); assertEquals(setOf(720, 360), runBlocking { k.probe(j) }.heights.keys)
        k.set { it.copy(folder = null) }; k.redo(j.id, none.copy(height = 360), "換了名字"); val r = runBlocking { k.jobs.first { l -> l.first { it.id == j.id }.state.active }; stopped(j.id) }
        ok(r, 360); assertEquals("換了名字", r.name); assertFalse("直接存檔" in k.log(j.id)); assertEquals(1, k.jobs.value.size) }

    private fun sh(c: String) = android.os.ParcelFileDescriptor.AutoCloseInputStream(InstrumentationRegistry.getInstrumentation().uiAutomation.executeShellCommand(c)).bufferedReader().use { it.readText() }.trim()
    private fun carry(l: List<LibItem>, to: String, move: Boolean): String = runBlocking { val said = async(start = CoroutineStart.UNDISPATCHED) { k.said.first() }
        k.transfer(l, android.provider.DocumentsContract.buildTreeDocumentUri("com.android.externalstorage.documents", "primary:Documents/$to"), to, move); withTimeout(20_000) { said.await() } }
    /** 資料夾的寫入權限只能由人在選擇畫面給：先在 App 裡選過一次 Documents/VidNomTest，這項測試才會執行。 */
    @Test fun 匯出和移動_字幕跟著影片() { val dir = "VidNomTest"; org.junit.Assume.assumeTrue("還沒選過 Documents/$dir", app.contentResolver.persistedUriPermissions.any { it.isWritePermission && it.uri.toString().endsWith("Documents%2F$dir") }); sh("rm -rf /sdcard/Documents/$dir"); sh("mkdir -p /sdcard/Documents/$dir")
        try { val sep = Choice(subMode = SubMode.SEPARATE, langs = "zh")
            val a = eat("$web/watch", sep, ref("/fmp4/master.m3u8"), "e2e 搬家"); ok(a, 720); val b = eat("$web/watch", sep, ref("/fmp4/master.m3u8"), "e2e 搬家"); ok(b, 720)
            val lib = k.library.value; assertEquals(listOf(1, 1), lib.map { it.subs!!.size }); lib.forEach { assertEquals("舊版沒記錄的也要找得到", it.subs, k.subsOf(it.copy(subs = null))) }
            assertTrue(carry(lib, dir, false).startsWith("已匯出 2 支影片和 2 個字幕檔")); assertEquals("匯出不改片庫", lib, k.library.value)
            val names = sh("ls /sdcard/Documents/$dir").lines().sorted(); assertEquals("$names", 4, names.size)
            names.filter { it.endsWith(".mp4") }.forEach { v -> assertEquals("$names", 1, names.count { it.endsWith(".srt") && it.startsWith(v.removeSuffix("mp4")) }) }
            sh("rm -rf /sdcard/Documents/$dir"); sh("mkdir -p /sdcard/Documents/$dir")
            assertTrue(carry(lib, dir, true).startsWith("已移動 2 支影片和 2 個字幕檔")); val now = k.library.value
            lib.forEach { v -> (listOf(v.uri) + v.subs!!).forEach { u -> assertTrue("原檔應該刪掉了", runCatching { app.contentResolver.openInputStream(Uri.parse(u))!!.close() }.isFailure) } }
            assertEquals(4, sh("ls /sdcard/Documents/$dir").lines().size); assertEquals(now.map { it.uri }.toSet(), k.jobs.value.map { it.outputs[0] }.toSet()); assertTrue(playAll(now[0].uri).size > 900)
            assertTrue(carry(now, dir, true).startsWith("2 支本來就在這個資料夾"))
        } finally { sh("rm -r /sdcard/Documents/$dir") } }
    @Test fun 圖床暫時給圖片_回頭重抓就完整() { val j = eat("$web/watch", none, ref("/flaky.m3u8"), "e2e flaky", 90); ok(j, 720); assertEquals("應該全部是原畫質", "", j.note); assertTrue("晚點回頭補" in k.log(j.id)) }
    @Test fun 最高畫質壞掉改用其他畫質() = ok(eat("$web/watch", none, ref("/half.m3u8"), "e2e half"), 360)
    @Test fun 播放鍵沒反應_重新載入後成功() { knob("hits=0"); val j = eat("http://localhost:8099/stuck", none, null, "e2e stuck", 70); ok(j, 720); assertTrue("重新載入網頁" in k.log(j.id)) }
    @Test fun 舊版留下的壞分段要重抓() = runBlocking { knob("slow=2"); val id: Long; try { k.add("$web/watch", none, "e2e 壞段", media = ref("/aes/master.m3u8")); id = k.jobs.value[0].id; val d = File(box.getExternalFilesDir(null), "parts/$id/v720")
        until { d.listFiles().orEmpty().count { it.extension == "ts" } >= 3 }; k.pause(id); delay(1500); d.listFiles()!!.first { it.extension == "ts" }.writeBytes("RIFF....WEBP".toByteArray()) } finally { knob("slow=0") }; k.resume(id); ok(stopped(id), 720) }

    @Test fun 改格式看過的網頁直接接著用() = runBlocking { val n = hits(); val u = "http://localhost:8099/watch"; assertEquals(listOf(720, 360), k.probe(u).heights.keys.toList()); k.unpeek(u); k.add(u, none); ok(stopped(k.jobs.value[0].id), 720); assertEquals("網頁應該只開一次", 1, hits() - n) }
    @Test fun 解析中移除_下一支不受影響() = runBlocking { repeat(3) { r -> k.add("http://localhost:8099/watch", none); val id = k.jobs.value[0].id; until { k.jobs.value.first { it.id == id }.note.isNotEmpty() }; delay(r * 1500L); k.remove(id) }
        k.add("http://localhost:8099/watch", none); ok(stopped(k.jobs.value[0].id, 40), 720) }
    @Test fun 解析時網頁程序被系統收掉_自動重開() = runBlocking { k.add("http://localhost:8099/watch", none); val id = k.jobs.value[0].id; until { "按下播放" in k.log(id) }; crashWeb(); ok(stopped(id), 720); assertTrue(k.log(id), "重開一次" in k.log(id)) }
    @Test fun 授權停止更新_重新打開網頁接著吃() = runBlocking { knob("slow=2"); try { k.add("http://127.0.0.1:8099/token-page", none); val id = k.jobs.value[0].id
        val dir = File(box.getExternalFilesDir(null), "parts/$id/v720"); until(40) { dir.listFiles().orEmpty().count { it.extension == "ts" } >= 3 }; crashWeb(); ok(stopped(id, 90), 720); assertTrue(k.log(id), "重新打開網頁接著吃" in k.log(id)) } finally { knob("slow=0") } }
    @Test fun 不排隊現在就吃() = runBlocking { knob("slow=3"); try { k.set { it.copy(parallel = 1) }; 
        fun add(n: String): Long { k.add("$web/watch", none, n, media = ref("/aes/master.m3u8")); return k.jobs.value[0].id }
        fun st(i: Long) = k.jobs.value.first { it.id == i }.state
        val a = add("e2e a"); val b = add("e2e b")
        until { st(a) == JobState.EAT }; delay(500); assertEquals(JobState.WAIT, st(b)); k.rush(b); until { st(b) == JobState.EAT }; assertEquals(JobState.EAT, st(a)); k.remove(a); k.remove(b) } finally { knob("slow=0"); k.set { it.copy(parallel = 2) } } }
    @Test fun 嗅探頁_網頁程序被收掉App不會關閉() { val i = InstrumentationRegistry.getInstrumentation(); val sc = MainScope()
        val act = i.startActivitySync(android.content.Intent(app, io.github.j7johnny.vidnom.core.ui.MainActivity::class.java).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)); lateinit var b: io.github.j7johnny.vidnom.core.ui.Browser
        try { i.runOnMainSync { b = io.github.j7johnny.vidnom.core.ui.Browser(act, Rules(rules), sc) {}; b.show(true); b.go("http://localhost:8099/watch") }; runBlocking { until { b.title.startsWith("夜市") }; val n = hits(); crashWeb(); until { hits() > n && b.title.startsWith("夜市") } }
        } finally { i.runOnMainSync { b.close(); act.finish() }; sc.cancel() } }

    @Test fun 嗅探頁_驗證完成後通知佇列() { knob("verified=0"); val i = InstrumentationRegistry.getInstrumentation()
        val act = i.startActivitySync(android.content.Intent(app, io.github.j7johnny.vidnom.core.ui.MainActivity::class.java).addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK)); val passed = CompletableDeferred<String>(); val sc = MainScope()
        lateinit var b: io.github.j7johnny.vidnom.core.ui.Browser
        try { i.runOnMainSync { b = io.github.j7johnny.vidnom.core.ui.Browser(act, Rules(rules), sc) { passed.complete(it) }; b.verify("http://127.0.0.1:8099/check-page"); b.show(true) }
            runBlocking { withTimeout(15_000) { while (!b.challenged) delay(100) }; assertFalse(passed.isCompleted)
                i.runOnMainSync { b.web.evaluateJavascript("document.querySelector('button').click()", null) }; assertEquals("127.0.0.1", withTimeout(15_000) { passed.await() }) }
        } finally { i.runOnMainSync { b.close(); act.finish() }; sc.cancel() } }

    @Test fun ytdlp_下載網頁影片() { runBlocking { println("yt-dlp ${yt.version()}") }; ok(runBlocking { val d = File(box.filesDir, "yt").apply { deleteRecursively(); mkdirs() }; val ticks = mutableListOf<Float>()
        yt.fetch(io.github.j7johnny.vidnom.core.engine.FetchTask("$web/720.mp4?x=1", none, d), { t -> t.pct?.let { ticks += it } }) { android.util.Log.i("e2e", it) }
        assertTrue("沒有進度", ticks.isNotEmpty()); assertEquals("進度倒退", ticks.sorted(), ticks); Job(1, "", "", "", none, JobState.DONE, outputs = listOf(Uri.fromFile(File(d, "out.mp4")).toString())) }, 720) }
}
