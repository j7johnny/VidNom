package io.github.j7johnny.vidnom.core.web

import io.github.j7johnny.vidnom.core.MediaType
import io.github.j7johnny.vidnom.core.clock
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** 聞到的一個媒體。 */
data class Scent(
    val key: String, val url: String, val type: MediaType, val page: String, val headers: Map<String, String>,
    val heights: List<Int> = emptyList(), val seconds: Double = 0.0, val size: Long = 0, val drm: Boolean = false,
    val live: Boolean = false, val ad: Boolean = false, val branch: Boolean = false, val probed: Boolean = false,
) {
    /** 不為 null 表示預設藏起來。 */
    val hidden: String? get() = when {
        branch -> "畫質分支"
        ad -> "疑似廣告"
        size in 1 until (if (type == MediaType.AUDIO) 50_000L else 300_000L) -> "小片段"
        seconds > 0 && seconds < 30 -> "短片，可能是廣告"
        else -> null
    }
    val meta: String get() = when {
        drm -> "有版權保護，無法下載"
        live -> "直播中，目前不支援"
        !probed && heights.isEmpty() -> "${type.label}，正在看有哪些畫質"
        else -> listOfNotNull(
            heights.firstOrNull()?.let { h -> "${h}p" + if (heights.size > 1) "，另有 " + heights.drop(1).take(3).joinToString("、") { "${it}p" } else "" } ?: type.label,
            seconds.takeIf { it > 0 }?.let(::clock), size.takeIf { it > 0 }?.let(::sizeOf)).joinToString("，")
    }
    private fun sizeOf(b: Long) = io.github.j7johnny.vidnom.core.sizeText(b)
}

object Classify {
    private val SEGMENT = Regex("""\.(?:ts|m4s|m4f|aac|cmfv|cmfa)$|/(?:seg|segment|chunk|frag|fragment)[-_]?\d|[-_](?:seg|chunk|frag)[-_]?\d+\.""")
    private val VIDEO = listOf(".mp4", ".webm", ".mkv", ".flv", ".mov", ".m4v", ".avi", ".wmv")
    private val AUDIO = listOf(".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac", ".weba")
    private val SUBS = listOf(".vtt", ".srt", ".ass", ".ttml")

    fun media(url: String, mime: String = ""): MediaType? {
        val p = url.toHttpUrlOrNull()?.encodedPath?.lowercase() ?: return null
        val m = mime.lowercase()
        return when {
            p.endsWith(".m3u8") || "mpegurl" in m -> MediaType.HLS
            p.endsWith(".mpd") || "dash+xml" in m -> MediaType.DASH
            SEGMENT.containsMatchIn(p) || "mp2t" in m || "iso.segment" in m -> null
            VIDEO.any(p::endsWith) || m.startsWith("video/") -> MediaType.FILE
            AUDIO.any(p::endsWith) || m.startsWith("audio/") -> MediaType.AUDIO
            else -> null
        }
    }
    fun subtitle(url: String, mime: String = ""): String? {
        val p = url.toHttpUrlOrNull()?.encodedPath?.lowercase() ?: return null
        return SUBS.firstOrNull(p::endsWith)?.drop(1) ?: if ("text/vtt" in mime) "vtt" else null
    }
    /** 同一檔案常帶不同的授權或範圍參數，用主機加路徑當作同一個。 */
    fun key(url: String) = url.toHttpUrlOrNull()?.let { it.host + it.encodedPath } ?: url
    private val CHALLENGE = Regex("請稍候|just a moment|attention required|cloudflare", RegexOption.IGNORE_CASE)
    fun isChallenge(title: String?) = title != null && CHALLENGE.containsMatchIn(title)
}
