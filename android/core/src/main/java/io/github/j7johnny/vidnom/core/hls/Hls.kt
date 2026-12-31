package io.github.j7johnny.vidnom.core.hls

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

data class Variant(val url: String, val height: Int, val bandwidth: Long, val audio: String?, val subs: String?)
data class Rendition(val type: String, val group: String, val lang: String, val url: String?, val default: Boolean)
data class Master(val variants: List<Variant>, val renditions: List<Rendition>, val drm: Boolean) {
    /** 不超過指定高度的最高畫質；都超過時取最低的那個。 */
    fun pick(max: Int?): Variant {
        val s = variants.sortedWith(compareByDescending<Variant> { it.height }.thenByDescending { it.bandwidth })
        return if (max == null) s.first() else s.firstOrNull { it.height in 1..max } ?: s.firstOrNull { it.height == 0 } ?: s.last()
    }
    fun audioFor(v: Variant) = renditions.filter { it.type == "AUDIO" && it.group == v.audio && it.url != null }
        .let { r -> r.firstOrNull { it.default } ?: r.firstOrNull() }
    fun subsFor(v: Variant) = renditions.filter { it.type == "SUBTITLES" && it.group == v.subs && it.url != null }
}
data class Key(val uri: String, val iv: ByteArray?)
data class Range(val start: Long, val length: Long)
data class InitMap(val url: String, val range: Range?)
data class Segment(val url: String, val seconds: Double, val seq: Long, val key: Key?, val map: InitMap?, val range: Range?, val gap: Boolean)
data class Playlist(val segments: List<Segment>, val live: Boolean, val drm: Boolean) { val seconds get() = segments.sumOf { it.seconds } }

object Hls {
    fun isPlaylist(text: String) = text.trimStart('\uFEFF', ' ', '\r', '\n').startsWith("#EXTM3U")
    fun isMaster(text: String) = "#EXT-X-STREAM-INF" in text

    private val ATTR = Regex("""([A-Z0-9-]+)=("[^"]*"|[^,]*)""")
    private fun attrs(line: String) = ATTR.findAll(line.substringAfter(':')).associate { it.groupValues[1] to it.groupValues[2].trim('"') }
    private fun join(base: String, ref: String) = base.toHttpUrlOrNull()?.resolve(ref.trim())?.toString() ?: ref

    /** 只有一般 AES-128 可以解；其他金鑰格式都是 DRM，不處理。 */
    private fun isDrm(a: Map<String, String>) = (a["METHOD"] ?: "NONE") !in setOf("NONE", "AES-128") || (a["KEYFORMAT"] ?: "identity") != "identity"

    fun master(text: String, base: String): Master {
        val lines = text.lines().map { it.trim() }
        val vs = mutableListOf<Variant>(); val rs = mutableListOf<Rendition>(); var drm = false
        lines.forEachIndexed { i, l ->
            when {
                l.startsWith("#EXT-X-STREAM-INF") -> {
                    val a = attrs(l); val u = lines.drop(i + 1).firstOrNull { it.isNotEmpty() && !it.startsWith("#") } ?: return@forEachIndexed
                    vs += Variant(join(base, u), a["RESOLUTION"]?.substringAfter('x')?.toIntOrNull() ?: 0, a["BANDWIDTH"]?.toLongOrNull() ?: 0, a["AUDIO"], a["SUBTITLES"])
                }
                l.startsWith("#EXT-X-MEDIA:") -> attrs(l).let { a ->
                    rs += Rendition(a["TYPE"].orEmpty(), a["GROUP-ID"].orEmpty(), a["LANGUAGE"] ?: a["NAME"] ?: "und", a["URI"]?.let { join(base, it) }, a["DEFAULT"] == "YES") }
                l.startsWith("#EXT-X-SESSION-KEY") -> if (isDrm(attrs(l))) drm = true
            }
        }
        return Master(vs, rs, drm)
    }

    fun media(text: String, base: String): Playlist {
        val out = mutableListOf<Segment>()
        var sec = 0.0; var key: Key? = null; var map: InitMap? = null; var range: Range? = null; var gap = false; var drm = false
        var seq = 0L; var end = false; val tail = HashMap<String, Long>()
        fun range(s: String, url: String): Range { val n = s.substringBefore('@').toLong(); val o = if ('@' in s) s.substringAfter('@').toLong() else tail[url] ?: 0; tail[url] = o + n; return Range(o, n) }
        var pending: String? = null
        for (raw in text.lines()) {
            val l = raw.trim()
            when {
                l.isEmpty() -> {}
                l.startsWith("#EXTINF:") -> sec = l.substringAfter(':').substringBefore(',').trim().toDoubleOrNull() ?: 0.0
                l.startsWith("#EXT-X-MEDIA-SEQUENCE:") -> seq = l.substringAfter(':').trim().toLongOrNull() ?: 0
                l.startsWith("#EXT-X-KEY:") -> { val a = attrs(l)
                    if (isDrm(a)) drm = true
                    key = if (a["METHOD"] == "AES-128" && a["URI"] != null) Key(join(base, a["URI"]!!), a["IV"]?.let(::hex)) else null }
                l.startsWith("#EXT-X-MAP:") -> { val a = attrs(l); val u = join(base, a["URI"].orEmpty()); map = InitMap(u, a["BYTERANGE"]?.let { range(it, u) }) }
                l.startsWith("#EXT-X-BYTERANGE:") -> pending = l.substringAfter(':').trim()
                l.startsWith("#EXT-X-DISCONTINUITY") && !l.startsWith("#EXT-X-DISCONTINUITY-SEQUENCE") -> gap = true
                l.startsWith("#EXT-X-ENDLIST") -> end = true
                l.startsWith("#") -> {}
                else -> { val u = join(base, l); range = pending?.let { range(it, u) }
                    out += Segment(u, sec, seq++, key, map, range, gap); gap = false; pending = null; sec = 0.0 }
            }
        }
        return Playlist(out, !end, drm)
    }

    private fun hex(s: String): ByteArray { val h = s.removePrefix("0x").removePrefix("0X").padStart(32, '0'); return ByteArray(16) { h.substring(it * 2, it * 2 + 2).toInt(16).toByte() } }
    fun ivOf(s: Segment) = s.key?.iv ?: ByteArray(16).also { for (i in 0 until 8) it[15 - i] = (s.seq shr (8 * i)).toByte() }
}

/** 狀態碼是 200，拿到的卻是圖片或網頁。有些網站把分段偽裝成圖片放在圖床，圖床有時會真的把它轉檔成小圖，過幾分鐘又恢復；所以不等於影片被刪除。 */
class DeadSource(val what: String) : java.io.IOException("來源給的不是影片：$what")
/** 其他段都好了，只差這幾段；進度都留著，晚點再補。 */
class Gaps(val count: Int, val seconds: Double) : java.io.IOException("還差 $count 段")
/** 同一支影片的其他畫質，用來補上壞掉的分段。 */
class Donor(val height: Int, val url: String)
/** 下載結果有哪些段是補的、哪些段沒有。 */
class Repairs(val patched: Map<Int, Int>, val missing: List<Int>, private val list: Playlist) {
    private fun clock(s: Double) = s.toInt().let { if (it >= 3600) "%d:%02d:%02d".format(it / 3600, it / 60 % 60, it % 60) else "%d:%02d".format(it / 60, it % 60) }
    private fun span(l: Collection<Int>) = l.sumOf { list.segments[it].seconds }.let { if (it < 60) "${Math.round(it)} 秒" else "${it.toInt() / 60} 分 ${it.toInt() % 60} 秒" }
    /** 給使用者看的說明；完整無缺時是空字串。 */
    fun say(): String {
        val from = missing.filter { it - 1 !in missing }.map { i -> clock(list.segments.take(i).sumOf { it.seconds }) }
        return listOfNotNull(
            if (patched.isEmpty()) null else "來源有 ${patched.size} 段拿不到，已用 ${patched.values.distinct().sortedDescending().joinToString("、") { "${it}p" }} 補上（共 ${span(patched.keys)}）",
            if (missing.isEmpty()) null else "來源少了 ${span(missing)}，播到 ${from.take(4).joinToString("、")}${if (from.size > 4) " 等 ${from.size} 處" else ""} 畫面會停住").joinToString("；")
    }
}

/** 有些網站在每個分段前加一張 PNG 假裝是圖片；去掉它，並確認後面真的是 MPEG-TS。 */

object TsFix {
    private val PNG = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A)
    private const val SYNC: Byte = 0x47
    fun isPng(d: ByteArray) = d.size > 8 && PNG.indices.all { d[it] == PNG[it] }
    private fun tsAt(d: ByteArray, i: Int) = i < d.size && d[i] == SYNC && (i + 188 >= d.size || d[i + 188] == SYNC) && (i + 376 >= d.size || d[i + 376] == SYNC)
    private fun String.at(d: ByteArray, i: Int) = d.size >= i + length && indices.all { d[i + it] == this[it].code.toByte() }
    /** 開頭看起來像影片或聲音。舊檔案也用這個檢查，免得把壞分段當成已完成。 */
    fun looksGood(d: ByteArray) = tsAt(d, 0) || listOf("ftyp", "styp", "moof", "moov", "sidx", "emsg", "prft", "free", "mdat").any { it.at(d, 4) } || "ID3".at(d, 0) ||
        d.size > 1 && d[0] == 0xFF.toByte() && (d[1].toInt() and 0xE0) == 0xE0 && !(d[1] == 0xD8.toByte()) || d.size > 1 && d[0] == 0x0B.toByte() && d[1] == 0x77.toByte()
    /** 取出真正的影片資料；沒有的話說明拿到了什麼。 */
    fun clean(d: ByteArray): ByteArray {
        val r = if (isPng(d)) runCatching { strip(d) }.getOrNull() else d
        if (r != null && looksGood(r)) return r
        // 其他偽裝：前面塞了別的檔頭，後面才是影片
        for (i in 1 until minOf(d.size - 188 * 3, 1 shl 16)) if (tsAt(d, i)) return d.copyOfRange(i, d.size)
        throw DeadSource(when { isPng(d) || "RIFF".at(d, 0) || "GIF8".at(d, 0) || d.size > 1 && d[0] == 0xFF.toByte() && d[1] == 0xD8.toByte() -> "圖片"; d.size > 1 && d[0] == '<'.code.toByte() -> "網頁"; else -> "不明內容" } + "，${d.size} 位元組")
    }
    fun strip(d: ByteArray): ByteArray {
        if (!isPng(d)) return d
        var at = 8
        while (true) {
            require(at + 12 <= d.size) { "分段開頭的圖片不完整" }
            val len = ((d[at].toInt() and 255) shl 24) or ((d[at + 1].toInt() and 255) shl 16) or ((d[at + 2].toInt() and 255) shl 8) or (d[at + 3].toInt() and 255)
            require(len in 0..(1 shl 20) && at + 12 + len <= d.size) { "分段開頭的圖片格式異常" }
            val end = d[at + 4] == 'I'.code.toByte() && d[at + 5] == 'E'.code.toByte() && d[at + 6] == 'N'.code.toByte() && d[at + 7] == 'D'.code.toByte()
            at += 12 + len
            if (end) break
        }
        val n = d.size - at
        require(n > 0 && n % 188 == 0 && (at until d.size step 188).all { d[it] == SYNC }) { "圖片後面不是有效的影片資料" }
        return d.copyOfRange(at, d.size)
    }
}

object Subs {
    fun isThumbnailTrack(t: String) = "#xywh=" in t.lowercase().replace(" ", "") ||
        Regex("""(?im)^\s*\S+\.(?:jpg|jpeg|png|webp)(?:[?#]\S*)?\s*$""").containsMatchIn(t)
    private val TIME = Regex("""(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})""")
    /** WebVTT → SRT：手機播放器對 SRT 的支援最廣。多段 VTT 可直接接在一起傳入。 */
    fun toSrt(vtt: String): String {
        val out = StringBuilder(); var n = 0; var last = ""
        for (block in vtt.replace("\r", "").split(Regex("\n{2,}"))) {
            val lines = block.lines(); val i = lines.indexOfFirst { TIME.containsMatchIn(it) }; if (i < 0) continue
            val g = TIME.find(lines[i])!!.groupValues
            val body = lines.drop(i + 1).joinToString("\n") { it.replace(Regex("""</?(?:c|v|lang|ruby|rt)[^>]*>|<\d[\d:.]*>"""), "").replace("&nbsp;", " ").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&") }.trim()
            if (body.isEmpty()) continue
            fun t(o: Int) = "%02d:%s:%s,%s".format(g[o].ifEmpty { "0" }.toInt(), g[o + 1], g[o + 2], g[o + 3])
            val cue = "${t(1)} --> ${t(5)}\n$body"
            if (cue == last) continue   // 分段交界的字幕會重複一次
            last = cue; out.append(++n).append('\n').append(cue).append("\n\n")
        }
        return out.toString()
    }
}
