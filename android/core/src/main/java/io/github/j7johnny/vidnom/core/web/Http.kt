package io.github.j7johnny.vidnom.core.web

import android.webkit.CookieManager
import io.github.j7johnny.vidnom.core.Trouble
import kotlinx.coroutines.*
import okhttp3.*
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

class HttpError(val code: Int) : IOException("HTTP $code")

/** 下載用連線：沿用內建瀏覽器的 Cookie 與當時的 Referer，讓伺服器看到同一個工作階段。 */
object Http {
    val client: OkHttpClient = OkHttpClient.Builder().connectTimeout(20, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS)
        .dispatcher(Dispatcher().apply { maxRequests = 32; maxRequestsPerHost = 12 }).build()
    @Volatile var agent = "Mozilla/5.0"
    fun cookies(url: String): String? = runCatching { CookieManager.getInstance().getCookie(url) }.getOrNull()

    fun request(url: String, headers: Map<String, String>, range: String? = null): Request {
        val b = runCatching { Request.Builder().url(url) }.getOrElse { throw Trouble("影片網址格式不正確") }
        b.header("User-Agent", agent)
        headers.forEach { (k, v) -> if (!k.equals("range", true) && !k.equals("accept-encoding", true) && !k.equals("cookie", true)) runCatching { b.header(k, v) } }
        cookies(url)?.let { b.header("Cookie", it) }
        range?.let { b.header("Range", it) }
        return b.build()
    }

    suspend fun open(req: Request): Response = suspendCancellableCoroutine { c ->
        val call = client.newCall(req)
        c.invokeOnCancellation { call.cancel() }
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) { if (c.isActive) c.resumeWithException(e) }
            override fun onResponse(call: Call, response: Response) { c.resume(response) { _, r, _ -> r.close() } }
        })
    }
    private suspend fun <T> read(req: Request, use: (Response) -> T): T = open(req).let { r ->
        withContext(Dispatchers.IO) { r.use { if (!it.isSuccessful) throw HttpError(it.code); use(it) } } }

    suspend fun bytes(url: String, headers: Map<String, String>, range: String? = null): ByteArray = read(request(url, headers, range)) { it.body.bytes() }
    /** 讀文字清單；過大時截斷，避免把影片當文字整個讀進來。 */
    suspend fun text(url: String, headers: Map<String, String>, limit: Long = 4_000_000): String =
        read(request(url, headers)) { r -> r.body.source().let { s -> s.request(limit); s.buffer.snapshot(minOf(s.buffer.size, limit).toInt()).utf8() } }
    /** 只問大小與類型。 */
    suspend fun head(url: String, headers: Map<String, String>): Pair<Long, String> = read(request(url, headers, "bytes=0-0")) {
        (it.header("Content-Range")?.substringAfterLast('/')?.toLongOrNull() ?: if (it.code == 200) it.body.contentLength().coerceAtLeast(0) else 0) to it.header("Content-Type").orEmpty() }

    /** 連線問題重試；4xx（授權、找不到）重試一次就放棄。 */
    suspend fun <T> retry(times: Int = 5, block: suspend () -> T): T {
        var n = 0
        while (true) try { return block() } catch (e: IOException) {
            currentCoroutineContext().ensureActive()
            if (e is Expired || ++n >= times || e is io.github.j7johnny.vidnom.core.hls.DeadSource && n >= 2 || (e is HttpError && e.code in 400..499 && e.code != 429 && n >= 2)) throw e
            delay(500L * (1 shl minOf(n, 4)))
        }
    }
}
