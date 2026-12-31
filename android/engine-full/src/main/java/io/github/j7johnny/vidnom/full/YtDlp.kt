package io.github.j7johnny.vidnom.full

import android.content.Context
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLException
import com.yausername.youtubedl_android.YoutubeDLRequest
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.hls.KEEP_TIME
import io.github.j7johnny.vidnom.core.engine.*
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject
import java.io.File
import java.util.concurrent.atomic.AtomicLong
import kotlin.coroutines.resume

/** yt-dlp 引擎。解開 Python 環境、保持更新、遇到 YouTube 擋人時改用其他用戶端再試。 */
class YtDlp(private val app: Context) : Engine {
    override val name = "yt-dlp"
    private val lock = Mutex(); private var ready = false
    private val serial = AtomicLong()
    private val prefs = app.getSharedPreferences("ytdlp", Context.MODE_PRIVATE)

    internal suspend fun ready() = withContext(Dispatchers.IO) {
        lock.withLock {
            if (!ready) try { YoutubeDL.getInstance().init(app); FFmpeg.getInstance().init(app); ready = true }
            catch (e: YoutubeDLException) { throw Trouble("下載引擎啟動失敗，請確認手機還有空間", cause = e) }
        }
    }
    override suspend fun version(): String? { ready(); return YoutubeDL.getInstance().versionName(app) ?: YoutubeDL.getInstance().version(app) }

    override suspend fun update(): String { ready(); return withContext(Dispatchers.IO) {
        lock.withLock {
            try { YoutubeDL.getInstance().updateYoutubeDL(app, YoutubeDL.UpdateChannel.STABLE) }
            catch (e: Exception) { throw Trouble("更新失敗，請檢查網路後再試", cause = e) }
            prefs.edit().putLong("checked", System.currentTimeMillis()).apply()
        }
        YoutubeDL.getInstance().versionName(app) ?: "最新"
    } }
    /** 網站常改版：每週在下載前自動更新一次，失敗就用現有版本。 */
    private suspend fun fresh(log: (String) -> Unit) {
        ready()
        if (System.currentTimeMillis() - prefs.getLong("checked", 0) < 7 * 86_400_000L) return
        log("更新下載引擎…")
        withTimeoutOrNull(90_000) { runCatching { log("下載引擎：${update()}") }.onFailure { if (it is CancellationException) throw it; log("更新失敗，沿用現有版本") } }
    }

    private suspend fun run(url: String, args: List<String>, line: (String) -> Unit = {}): String = suspendCancellableCoroutine { c ->
        val id = "vn${serial.incrementAndGet()}"; val errors = ArrayDeque<String>()
        c.invokeOnCancellation { runCatching { YoutubeDL.getInstance().destroyProcessById(id) } }
        Thread({
            val r = runCatching {
                YoutubeDL.getInstance().execute(YoutubeDLRequest(url).addCommands(args), id, false) { _, _, l ->
                    if (l.startsWith("ERROR")) { errors += l; if (errors.size > 5) errors.removeFirst() }; line(l) }.out
            }.recoverCatching { e -> throw YtError(errors.lastOrNull() ?: e.message.orEmpty(), e) }
            if (c.isActive) c.resume(r)
        }, "yt-dlp-$id").start()
    }.getOrThrow()

    override suspend fun probe(url: String): Probe {
        fresh {}
        val o = json(attempts(url, {}) { extra -> run(url, extra + listOf("--dump-single-json", "--no-playlist", "--no-warnings", "--socket-timeout", "20")) })
        val sec = o.optDouble("duration", 0.0).let { if (it.isNaN()) 0.0 else it }
        fun size(f: JSONObject): Long = f.optLong("filesize").takeIf { it > 0 } ?: f.optLong("filesize_approx").takeIf { it > 0 }
            ?: (f.optDouble("tbr", 0.0).let { if (it.isNaN()) 0.0 else it } * 125 * sec).toLong()
        val fs = o.optJSONArray("formats").objects().filter { !it.optBoolean("has_drm") }
        val audio = fs.filter { it.str("vcodec") == "none" && it.str("acodec").let { a -> a != null && a != "none" } }.maxOfOrNull(::size) ?: 0
        val video = fs.filter { it.optInt("height") > 0 && it.str("vcodec") != "none" }.groupBy { it.optInt("height") }.mapValues { (_, l) ->
            val f = l.maxBy(::size); size(f).let { if (it > 0 && f.str("acodec") == "none") it + audio else it } }
        return Probe(o.optString("title"), sec, o.str("thumbnail"), video.toSortedMap(reverseOrder()), audio, o.optJSONObject("subtitles")?.keys()?.asSequence()?.filter { it != "live_chat" }?.toList().orEmpty())
    }

    override suspend fun playlist(url: String): List<Entry> {
        fresh {}
        return json(attempts(url, {}) { run(url, listOf("--flat-playlist", "--dump-single-json", "--yes-playlist", "--no-warnings")) }).optJSONArray("entries").objects()
            .mapNotNull { e -> (e.str("url") ?: e.str("webpage_url"))?.let { Entry(it, e.str("title") ?: "影片", e.optDouble("duration", 0.0).let { d -> if (d.isNaN()) 0.0 else d }) } }
    }
    private fun json(out: String) = out.lineSequence().firstOrNull { it.startsWith("{") }?.let { runCatching { JSONObject(it) }.getOrNull() } ?: throw Trouble("讀不到影片資訊", trySniff = true)

    override suspend fun fetch(task: FetchTask, on: (Tick) -> Unit, log: (String) -> Unit) {
        fresh(log)
        val c = task.choice; val meter = Meter()
        val args = buildList {
            addAll(listOf("--newline", "--no-mtime", "--no-playlist", "--continue", "--no-simulate", "--no-quiet", "--progress", "--windows-filenames",
                "-N", "4", "--retries", "8", "--fragment-retries", "8", "--socket-timeout", "25", "-P", task.dir.path, "-o", "out.%(ext)s",
                "--print", "before_dl:VNI|%(filesize,filesize_approx|0)s|%(duration|0)s|%(height|0)s|%(thumbnail|)s|%(title)s",
                "--progress-template", "download:VNP|%(progress.downloaded_bytes|0)s|%(progress.total_bytes,progress.total_bytes_estimate|0)s|%(progress.speed|0)s|%(info.format_id)s|%(progress.fragment_index|0)s|%(progress.fragment_count|0)s"))
            task.headers.forEach { (k, v) -> add("--add-headers"); add("$k:$v") }
            task.cookies?.let { add("--add-headers"); add("Cookie:$it") }
            when (c.kind) {
                Kind.VIDEO -> {
                    val h = c.height
                    addAll(listOf("-f", if (h == null) "bv*+ba/b" else "bv*[height<=$h]+ba/b[height<=$h]/bv*+ba/b", "-S", "res,fps,vcodec:h264,acodec:m4a",
                        "--merge-output-format", "mp4", "--remux-video", "mp4", "--embed-metadata"))
                    if (c.subMode != SubMode.NONE) addAll(listOf("--write-subs", "--sub-langs", langs(c.langs), "--convert-subs", "srt"))
                    if (c.subMode == SubMode.EMBED) add("--embed-subs")
                }
                Kind.AUDIO -> addAll(listOf("-f", "ba[ext=m4a]/ba/b", "-x", "--audio-format", c.audio, "--audio-quality", "0", "--embed-metadata") + if (c.audio == "mp3") listOf("--embed-thumbnail") else emptyList())
                Kind.SUBS -> addAll(listOf("--skip-download", "--write-subs", "--sub-langs", langs(c.langs), "--convert-subs", "srt"))
            }
        }
        attempts(task.url, log) { extra ->
            try {
                run(task.url, args + extra) { l ->
                    when {
                        l.startsWith("VNP|") -> meter.progress(l)?.let(on)
                        l.startsWith("VNI|") -> meter.info(l)?.let(on)
                        else -> { log(l); if (PACKING.containsMatchIn(l)) on(Tick(packing = true)) }
                    }
                }
            } catch (e: YtError) {
                // 字幕抓不到時 yt-dlp 會回報失敗，但影片其實已經好了
                if (task.dir.listFiles().orEmpty().none { it.name in setOf("out.mp4", "out.mp3", "out.m4a") }) throw e
                log("影片已完成，但有附加內容沒抓到：${e.message}"); ""
            }
        }
        if (c.kind == Kind.SUBS && task.dir.listFiles().orEmpty().none { it.extension == "srt" }) throw Trouble("這支影片沒有你要的語言字幕")
    }
    private fun langs(s: String) = s.split(',').joinToString(",") { "$it,$it-.*" } + ",-live_chat"

    /** 依序嘗試：一般 → 其他 YouTube 用戶端。只有「被擋」才換，影片不存在這類錯誤不重試。 */
    private suspend fun attempts(url: String, log: (String) -> Unit, block: suspend (List<String>) -> String): String {
        try { return block(emptyList()) } catch (e: YtError) {
            if ("youtu" !in url || !BLOCKED.containsMatchIn(e.message.orEmpty())) throw explain(e)
            log("${e.message}\n改用其他用戶端再試…")
        }
        try { return block(listOf("--extractor-args", "youtube:player_client=tv_simply,web_safari,mweb,android_vr,tv")) } catch (e: YtError) { throw explain(e) }
    }
    private fun explain(e: YtError): Trouble { val m = e.message.orEmpty(); fun has(vararg s: String) = s.any { m.contains(it, true) }
        return when {
            has("Unsupported URL") -> Trouble("這一頁沒有可直接下載的影片，到網頁裡聞聞看", true)
            has("DRM") -> Trouble("這支影片有版權保護，無法下載")
            has("not a bot", "Sign in to confirm") -> Trouble("網站暫時把這個網路當成機器人，請換個網路或晚點再試")
            has("Private video", "members-only", "login", "sign in", "cookies") -> Trouble("這支影片要登入才能看，目前不支援", true)
            has("not available in your country", "geo") -> Trouble("這支影片不開放你所在的地區觀看")
            has("Video unavailable", "removed", "404") -> Trouble("找不到這支影片，可能已被移除")
            has("live event", "Premieres in", "is live") -> Trouble("這支影片還沒開播或正在直播")
            has("No space left") -> Trouble("手機空間不足")
            has("resolve host", "Network is unreachable", "timed out", "Connection", "No address associated") -> Trouble("網路斷了，已經吃下去的都還在")
            else -> Trouble("下載引擎回報錯誤：" + m.removePrefix("ERROR:").trim().take(160).ifEmpty { "原因不明" }, true)
        }
    }
    private class YtError(m: String, e: Throwable) : Exception(m, e)

    /** 影片和聲音是分開下載的兩個檔案；把它們換算成一條不會倒退的進度。 */
    private class Meter {
        private var plan = 0L; private val sizes = LinkedHashMap<String, Pair<Long, Long>>(); private var top = 0f
        fun info(l: String): Tick? { val p = l.split('|', limit = 6); if (p.size < 6) return null
            plan = p[1].num().toLong(); return Tick(title = p[5], seconds = p[2].num(), height = p[3].num().toInt(), thumb = p[4].takeIf { it.startsWith("http") }) }
        fun progress(l: String): Tick? { val p = l.split('|'); if (p.size < 7) return null
            sizes[p[4]] = p[1].num().toLong() to p[2].num().toLong()
            val done = sizes.values.sumOf { it.first }; val total = maxOf(plan, sizes.values.sumOf { maxOf(it.second, it.first) })
            val frag = p[6].num(); val pct = if (plan <= 0 && frag > 0 && sizes.size == 1) p[5].num() / frag * 100 else if (total > 0) done * 100.0 / total else 0.0
            top = maxOf(top, pct.toFloat().coerceIn(0f, 99f)); return Tick(top, done, total, p[3].num().toLong()) }
        private fun String.num() = toDoubleOrNull() ?: 0.0
    }
    private companion object {
        val PACKING = Regex("""^\[(Merger|VideoRemuxer|ExtractAudio|EmbedSubtitle|Metadata|EmbedThumbnail)]""")
        val BLOCKED = Regex("not a bot|403|Requested format is not available|nsig|player response|Only images", RegexOption.IGNORE_CASE)
    }
}

/** 用 yt-dlp 套件附的 ffmpeg 封裝。 */
class FfmpegPacker(private val app: Context, private val yt: YtDlp) : Packer {
    override suspend fun pack(video: File, audio: File?, subs: List<Pair<File, String>>, out: File, log: (String) -> Unit) {
        val inputs = listOfNotNull(video, audio)
        ffmpeg(buildList {
            // 中間有缺段時照原本的時間播，不要自動往前擠
            if (inputs.any { it.extension == "m3u8" && KEEP_TIME in it.readText() }) addAll(listOf("-dts_delta_threshold", "1000000"))
            inputs.forEach { if (it.extension == "m3u8") addAll(listOf("-allowed_extensions", "ALL", "-protocol_whitelist", "file,crypto,data")); add("-i"); add(it.path) }
            subs.forEach { (f, _) -> add("-i"); add(f.path) }
            addAll(listOf("-map", "0:v:0?", "-map", if (audio != null) "1:a:0?" else "0:a:0?"))
            subs.forEachIndexed { i, (_, lang) -> addAll(listOf("-map", "${inputs.size + i}:0", "-metadata:s:s:$i", "language=${LANG3[lang.take(2)] ?: "und"}")) }
            addAll(listOf("-c", "copy")); if (subs.isNotEmpty()) addAll(listOf("-c:s", "mov_text"))
            addAll(listOf("-movflags", "+faststart", out.path))
        }, log)
    }
    override suspend fun toAudio(input: File, out: File, log: (String) -> Unit) {
        val pre = if (input.extension == "m3u8") listOf("-allowed_extensions", "ALL", "-protocol_whitelist", "file,crypto,data") else emptyList()
        if (out.extension == "m4a") try { return ffmpeg(pre + listOf("-i", input.path, "-vn", "-map", "0:a:0", "-c", "copy", out.path), log) } catch (e: Trouble) { log("無法直接取出音軌，改用轉檔") }
        ffmpeg(pre + listOf("-i", input.path, "-vn", "-map", "0:a:0") + (if (out.extension == "mp3") listOf("-c:a", "libmp3lame", "-q:a", "0") else listOf("-c:a", "aac", "-b:a", "192k")) + out.path, log)
    }
    private suspend fun ffmpeg(args: List<String>, log: (String) -> Unit) {
        yt.ready()
        val bin = File(app.applicationInfo.nativeLibraryDir, "libffmpeg.so")
        val pkg = File(app.noBackupFilesDir, "youtubedl-android/packages")
        val p = withContext(Dispatchers.IO) {
            ProcessBuilder(listOf(bin.path, "-hide_banner", "-loglevel", "warning", "-nostdin", "-y") + args).redirectErrorStream(true)
                .apply { environment()["LD_LIBRARY_PATH"] = listOf("python", "ffmpeg").joinToString(":") { "$pkg/$it/usr/lib" }; environment()["TMPDIR"] = app.cacheDir.path }.start() }
        val tail = ArrayDeque<String>()
        // 取消時要直接結束 ffmpeg；只中斷執行緒的話，讀取輸出的動作不會停
        val code = suspendCancellableCoroutine { c ->
            c.invokeOnCancellation { p.destroyForcibly() }
            Thread({ val r = runCatching { p.inputStream.bufferedReader().forEachLine { log(it); tail += it; if (tail.size > 8) tail.removeFirst() }; p.waitFor() }
                if (c.isActive) c.resume(r.getOrDefault(-1)) }, "ffmpeg").start()
        }
        if (code != 0) throw Trouble(if (tail.any { "No space left" in it }) "手機空間不足" else "封裝影片失敗（ffmpeg $code）")
    }
    private companion object { val LANG3 = mapOf("zh" to "chi", "en" to "eng", "ja" to "jpn", "ko" to "kor") }
}
