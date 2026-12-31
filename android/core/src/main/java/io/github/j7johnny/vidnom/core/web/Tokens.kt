package io.github.j7johnny.vidnom.core.web

import io.github.j7johnny.vidnom.core.Trouble
import kotlinx.coroutines.delay
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONObject

/** 播放器停止續約。重新打開網頁就能從停下的地方接著下載。 */
class Expired : java.io.IOException("網站的授權過期了")

/** 轉送播放器自己取得的短效授權；從不自行產生簽章。移植自桌面版 BrowserSession。 */
class Tokens(private val now: () -> Double = { System.currentTimeMillis() / 1000.0 }) {
    private data class Tok(val token: String, val expires: Double, val expiresText: String, val path: String)
    private val all = HashMap<Pair<String, String>, Tok>()
    @Volatile var closed = false

    fun observe(url: String) {
        val u = url.toHttpUrlOrNull() ?: return
        val t = Tok(u.queryParameter("token") ?: return, u.queryParameter("expires")?.toDoubleOrNull() ?: return,
            u.queryParameter("expires")!!, u.queryParameter("token_path") ?: return)
        if (!t.path.startsWith("/") || t.path == "/" || !match(u.encodedPath, t.path)) return
        synchronized(all) { val k = u.host to t.path; if (t.expires >= (all[k]?.expires ?: 0.0)) all[k] = t }
    }
    /** 播放器續約 API 的回應。只更新已經看過的路徑。 */
    fun renewed(body: String) {
        val o = runCatching { JSONObject(body) }.getOrNull()?.takeIf { it.optBoolean("success") }?.optJSONObject("data") ?: return
        val path = o.optString("tokenPath"); val text = o.opt("expires")?.toString() ?: return; val exp = text.toDoubleOrNull() ?: return
        if (o.optString("token").isEmpty()) return
        synchronized(all) { all.keys.filter { it.second == path }.forEach { if (exp >= all[it]!!.expires) all[it] = Tok(o.getString("token"), exp, text, path) } }
    }
    fun has(host: String) = synchronized(all) { all.keys.any { it.first == host } }

    suspend fun rewrite(url: String): String {
        val u = url.toHttpUrlOrNull() ?: return url
        var waited = 0
        while (true) {
            val t = synchronized(all) { all.filter { it.key.first == u.host && match(u.encodedPath, it.key.second) }.maxByOrNull { it.key.second.length }?.value } ?: return url
            if (t.expires > now() + 2) return u.newBuilder().setQueryParameter("token", t.token)
                .setQueryParameter("expires", t.expiresText).setQueryParameter("token_path", t.path).build().toString()
            if (closed || waited > 45_000) throw Expired()
            delay(200); waited += 200
        }
    }
    // CDN 路徑前可能多一層日期資料夾，所以「出現在路徑中」也算相符
    private fun match(path: String, prefix: String) = path.startsWith(prefix) || (prefix.length > 8 && prefix in path)
}
