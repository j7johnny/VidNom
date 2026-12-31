package io.github.j7johnny.vidnom.core.hls

import io.github.j7johnny.vidnom.core.Trouble
import io.github.j7johnny.vidnom.core.web.Expired
import io.github.j7johnny.vidnom.core.web.Http
import io.github.j7johnny.vidnom.core.web.HttpError
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import javax.crypto.Cipher
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec

/** 已收到的位元組與估計總量。 */
fun interface Gauge { fun at(done: Long, total: Long) }

/** 寫在本機清單裡：中間有缺，封裝時要保留原本的時間，字幕才不會跑掉。 */
const val KEEP_TIME = "#VIDNOM-KEEP-TIME"

/** 分段串流下載：每段各自存檔，停下來後只補沒有的段。 */
class HlsFetcher(private val headers: Map<String, String>, private val rewrite: suspend (String) -> String = { it }, private val lanes: Int = 6, private val rounds: Int = 3, private val pause: Long = 15_000) {
    private val keys = ConcurrentHashMap<String, ByteArray>()

    suspend fun load(url: String): Playlist {
        val text = Http.retry { Http.text(rewrite(url), headers) }
        if (!Hls.isPlaylist(text)) throw Trouble("網站給的不是影片清單，可能需要重新打開網頁", trySniff = true)
        return Hls.media(text, url).also {
            if (it.drm) throw Trouble("這支影片有版權保護，無法下載")
            if (it.live) throw Trouble("這是直播，目前只能下載播完的影片")
            if (it.segments.isEmpty()) throw Trouble("影片清單是空的")
        }
    }

    private suspend fun get(s: Segment) = decode(s, Http.bytes(rewrite(s.url), headers, s.range.header())).also { if (it.isEmpty()) throw Trouble("網站少給了一段影片，請稍後重試") }
    /** 這一段在來源已經沒有了，再抓也一樣。 */
    private fun lost(e: IOException) = e is DeadSource || e is HttpError && (e.code == 404 || e.code == 410)

    /** 抽查頭、中、尾三段，確認來源真的還有影片，才不會吃到最後才發現是空的。只壞一段的話之後可以補。 */
    suspend fun check(list: Playlist) = coroutineScope { val n = list.segments.size; val at = listOf(0, n / 2, n - 1).distinct()
        val bad = at.map { i -> async(Dispatchers.IO) { try { Http.retry { get(list.segments[i]) }; null } catch (e: IOException) { if (lost(e)) e else throw e } } }.awaitAll().filterNotNull()
        if (bad.size * 2 > at.size) throw bad[0] }

    /** 上一次 fetch 補了哪些、缺了哪些。 */
    var repairs: Repairs? = null; private set

    /** 回傳可交給封裝工具的本機清單。 */
    suspend fun fetch(list: Playlist, dir: File, gauge: Gauge, donors: List<Donor> = emptyList(), loose: Boolean = false, log: (String) -> Unit = {}, step: (String) -> Unit = {}): File = coroutineScope {
        dir.mkdirs()
        val stamp = File(dir, "count"); val mark = "${list.segments.size}"
        if (stamp.exists() && stamp.readText() != mark) dir.listFiles()?.forEach { it.delete() }   // 網站換了切法，舊的接不起來
        stamp.writeText(mark)
        val maps = list.segments.mapNotNull { it.map }.distinct().withIndex().associate { it.value to File(dir, "init${it.index}.mp4") }
        maps.forEach { (m, f) -> if (!f.exists()) save(f, Http.retry { Http.bytes(rewrite(m.url), headers, m.range.header()) }) }
        val files = list.segments.mapIndexed { i, s -> File(dir, "s%05d.%s".format(i, if (s.map != null) "m4s" else "ts")) }
        // 先前版本可能存下了壞分段
        files.forEach { f -> if (f.length() > 0 && !TsFix.looksGood(f.inputStream().use { it.readNBytes(400) })) f.delete() }
        val have = AtomicLong(files.sumOf { it.length() }); val count = AtomicInteger(files.count { it.length() > 0 })
        fun report() { val c = count.get(); if (c > 0) gauge.at(have.get(), have.get() / c * files.size) }
        report()
        fun keep(i: Int, d: ByteArray) { save(files[i], d); have.addAndGet(d.size.toLong()); count.incrementAndGet(); report() }
        // 補過的段記在小檔案裡，停下來再接續時才知道
        val patched = ConcurrentHashMap<Int, Int>(); val missing = java.util.concurrent.ConcurrentSkipListSet<Int>()
        fun mark(i: Int) = File(dir, "s%05d.patch".format(i))
        files.indices.forEach { i -> if (files[i].length() > 0 && mark(i).exists()) patched[i] = mark(i).readText().toIntOrNull() ?: 0 }
        val lists = HashMap<Donor, Playlist?>(); val turn = kotlinx.coroutines.sync.Mutex()   // 真的要補才去讀其他畫質的清單
        suspend fun listOf(d: Donor) = turn.withLock { if (d !in lists) lists[d] = try { load(d.url) } catch (e: Expired) { throw e } catch (e: IOException) { log("${d.height}p 的清單讀不到：${e.message}"); null }; lists[d] }
        /** 拿其他畫質的同一段來補。 */
        suspend fun spare(i: Int): Boolean { val s = list.segments[i]
            for (d in donors) {
                val x = listOf(d)?.segments?.takeIf { it.size == files.size }?.get(i) ?: continue
                if (s.map != null || x.map != null || kotlin.math.abs(x.seconds - s.seconds) > 0.1) continue
                val r = try { Http.retry { get(x) } } catch (e: IOException) { if (lost(e)) continue else throw e }
                mark(i).writeText("${d.height}"); patched[i] = d.height; keep(i, r); log("第 ${i + 1} 段改用 ${d.height}p"); return true
            }
            return false
        }
        val gate = Semaphore(lanes)
        files.forEachIndexed { i, f ->
            if (f.length() > 0) return@forEachIndexed
            gate.acquire()
            launch(Dispatchers.IO) {
                try {
                    val s = list.segments[i]
                    keep(i, try { Http.retry { get(s) } } catch (e: IOException) { if (!lost(e)) throw e; missing += i; log("第 ${i + 1} 段拿不到（${(e as? DeadSource)?.what ?: e.message}），晚點回頭補"); return@launch })
                } finally { gate.release() }
            }
        }
        coroutineContext.job.children.forEach { it.join() }
        // 回頭補：先重抓原本的，不行才用其他畫質，還不行就等一下再試
        suspend fun again(what: suspend (Int) -> Boolean) = coroutineScope { missing.toList().map { i -> launch(Dispatchers.IO) { gate.withPermit { if (what(i)) missing -= i } } }.joinAll() }
        for (round in 0..rounds) {
            if (missing.isEmpty()) break
            step("正在補 ${missing.size} 段"); if (round > 0) delay(pause)
            again { i -> try { keep(i, Http.retry { get(list.segments[i]) }); true } catch (e: IOException) { if (lost(e)) false else throw e } }
            again(::spare)
        }
        if (missing.isNotEmpty() && (!loose || missing.size == files.size)) throw Gaps(missing.size, missing.sumOf { list.segments[it].seconds })
        repairs = Repairs(patched.toSortedMap(), missing.toList(), list)
        File(dir, "local.m3u8").apply { writeText(local(list, files, maps, missing)) }
    }

    private suspend fun decode(s: Segment, raw: ByteArray): ByteArray {
        val plain = s.key?.let { k ->
            val key = keys[k.uri] ?: Http.bytes(rewrite(k.uri), headers).also { if (it.size != 16) throw Trouble("影片金鑰不正確，可能需要重新打開網頁"); keys[k.uri] = it }
            Cipher.getInstance("AES/CBC/PKCS5Padding").run { init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), IvParameterSpec(Hls.ivOf(s))); doFinal(raw) }
        } ?: raw
        return TsFix.clean(plain)
    }

    private fun local(p: Playlist, files: List<File>, maps: Map<InitMap, File>, missing: Set<Int>) = buildString {
        append("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:${(p.segments.maxOf { it.seconds } + 1).toInt()}\n#EXT-X-PLAYLIST-TYPE:VOD\n")
        if (missing.isNotEmpty() && p.segments.none { it.gap }) append("$KEEP_TIME\n")
        var map: InitMap? = null
        p.segments.forEachIndexed { i, s ->
            if (i in missing) return@forEachIndexed
            if (s.gap && i > 0) append("#EXT-X-DISCONTINUITY\n")
            if (s.map != map) { map = s.map; map?.let { append("#EXT-X-MAP:URI=\"${maps[it]!!.name}\"\n") } }
            append("#EXTINF:${s.seconds},\n${files[i].name}\n")
        }
        append("#EXT-X-ENDLIST\n")
    }
    private fun Range?.header() = this?.let { "bytes=${it.start}-${it.start + it.length - 1}" }
    private fun save(f: File, d: ByteArray) { val t = File(f.path + ".tmp"); t.writeBytes(d); if (!t.renameTo(f)) throw Trouble("手機空間不足或無法寫入") }

    /** 字幕清單：把每段文字接起來。 */
    suspend fun text(url: String): String {
        val t = Http.retry { Http.text(rewrite(url), headers) }
        if (!Hls.isPlaylist(t)) return t
        return Hls.media(t, url).segments.map { Http.retry { Http.text(rewrite(it.url), headers) } }.joinToString("\n\n")
    }
}

/** 單一檔案下載，支援從中斷處接續。 */
object FileFetcher {
    suspend fun fetch(url: String, headers: Map<String, String>, out: File, rewrite: suspend (String) -> String, gauge: Gauge) {
        if (out.exists()) return
        val part = File(out.path + ".part")
        Http.retry(8) {
            val have = part.length()
            val r = Http.open(Http.request(rewrite(url), headers, "bytes=$have-"))
            withContext(Dispatchers.IO) {
                r.use {
                    if (it.code == 416 && have > 0) return@use   // 已經收完
                    if (!it.isSuccessful) throw HttpError(it.code)
                    if (it.header("Content-Type").orEmpty().startsWith("text/html")) throw Trouble("網站給的是網頁，不是影片，請改用嗅探", trySniff = true)
                    val from = if (it.code == 206) have else 0L   // 不支援續傳就從頭來
                    val total = it.body.contentLength().let { n -> if (n < 0) 0 else n + from }
                    RandomAccessFile(part, "rw").use { f ->
                        f.setLength(from); f.seek(from); var at = from; val buf = ByteArray(1 shl 16); val src = it.body.byteStream()
                        while (true) { ensureActive(); val n = src.read(buf); if (n < 0) break; f.write(buf, 0, n); at += n; gauge.at(at, total) }
                        if (total > 0 && at < total) throw java.io.IOException("連線提早結束")
                    }
                }
            }
        }
        if (!part.renameTo(out)) throw Trouble("手機空間不足或無法寫入")
    }
}
