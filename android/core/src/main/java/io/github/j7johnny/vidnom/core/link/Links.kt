package io.github.j7johnny.vidnom.core.link

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONObject

/** site 不為 null 表示「認得」：可直接下載，不必嗅探。 */
data class Link(val url: String, val host: String, val site: String?)
data class Look(val links: List<Link>) { val known = links.filter { it.site != null }; val unknown = links.filter { it.site == null } }

enum class ListKind { NONE, MIXED, WHOLE }

class Recognizer(private val rules: Rules, knownSites: String, private val blocked: Set<String> = emptySet()) {
    private val known = JSONObject(knownSites).let { o -> o.keys().asSequence().associateWith { o.getString(it) } }

    fun look(text: String): Look {
        val full = FULL.findAll(text).map { it.value.trimEnd('.', ',', ';', ')', ']', '!', '?', '\'') }.toMutableList()
        val rest = FULL.replace(text, " ")
        for (m in BARE.findAll(rest)) {   // 沒有 https:// 的網址：整段只有它，或是認得的網站才算
            val u = "https://" + m.value.trimEnd('.', ',')
            val host = u.toHttpUrlOrNull()?.host ?: continue
            if (text.trim() == m.value || siteOf(u, host) != null) full += u
        }
        return Look(full.distinct().mapNotNull { u -> u.toHttpUrlOrNull()?.let { Link(u, it.host.removePrefix("www."), siteOf(u, it.host)) } })
    }

    fun siteOf(url: String, host: String = url.toHttpUrlOrNull()?.host.orEmpty()): String? {
        val up = parents(host)
        if (up.any { it in blocked }) return null
        rules.of(host)?.let { return it.label }
        if (FILE.containsMatchIn(url)) return "影片檔案"
        return up.firstNotNullOfOrNull { known[it] }
    }
    fun isBlocked(url: String) = parents(url.toHttpUrlOrNull()?.host.orEmpty()).any { it in blocked }

    /** 播放清單判斷，規則同桌面版。 */
    fun listKind(url: String): ListKind {
        val u = url.toHttpUrlOrNull() ?: return ListKind.NONE
        val path = u.encodedPath.trimEnd('/')
        if (u.queryParameter("list") != null) {
            val one = u.queryParameter("v") != null || u.host == "youtu.be" || path.startsWith("/shorts/") || path.startsWith("/embed/")
            return if (one) ListKind.MIXED else ListKind.WHOLE
        }
        if (parents(u.host).contains("youtube.com") && CHANNEL.containsMatchIn(path)) return ListKind.WHOLE
        return ListKind.NONE
    }
    fun withoutList(url: String): String = url.toHttpUrlOrNull()?.newBuilder()?.apply {
        listOf("list", "index", "start_radio", "pp").forEach { removeAllQueryParameters(it) } }?.build()?.toString() ?: url

    companion object {
        private const val STOP = """\s<>"\u3000-\u303f\uff00-\uffef"""
        private val FULL = Regex("""https?://[^$STOP]+""", RegexOption.IGNORE_CASE)
        private val BARE = Regex("""(?<![\w@.\-/])(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/[^$STOP]*)?""", RegexOption.IGNORE_CASE)
        val FILE = Regex("""^[^?#]+\.(mp4|m4v|mov|mkv|webm|m3u8|mpd|mp3|m4a)([?#]|$)""", RegexOption.IGNORE_CASE)
        private val CHANNEL = Regex("""^/(@|channel/|c/|user/)""")
    }
}

/** 去掉網頁標題裡的網站名稱等尾巴，以及廣告腳本塞的假通知。 */
fun cleanTitle(title: String, siteWords: List<String>): String {
    val norm = { s: String -> s.lowercase().replace(Regex("[^a-z0-9]"), "") }
    val words = siteWords.map(norm).filter { it.length > 2 }
    val t = title.replace(Regex("""^\(\d+\)\s*"""), "").replace(Regex("""^(New Message!?|新訊息)\s*""", RegexOption.IGNORE_CASE), "")
    val parts = t.split(Regex("""\s+[-|｜–—]\s+""")).filter { it.isNotBlank() }
    val keep = parts.filter { p -> words.none { it in norm(p) } }.ifEmpty { parts }
    return keep.joinToString(" - ").trim().ifEmpty { "影片" }
}

/** Android 檔名上限是 255 位元組，中文每字 3 位元組。 */
fun safeName(name: String): String {
    var n = name.replace(Regex("""[<>:"/\\|?*\x00-\x1f]"""), "_").trim().trimEnd('.', ' ').trimStart('.')
    while (n.toByteArray().size > 180) n = n.dropLast(if (n.last().isLowSurrogate()) 2 else 1)
    return n.trim().ifEmpty { "影片" }
}
