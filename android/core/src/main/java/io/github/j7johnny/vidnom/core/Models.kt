package io.github.j7johnny.vidnom.core

import org.json.JSONArray
import org.json.JSONObject

enum class Kind { VIDEO, AUDIO, SUBS }
enum class SubMode(val label: String) { SEPARATE("分開保存"), EMBED("放進影片裡"), NONE("不要字幕") }

/** WAIT 排隊；PARSE 解析網頁；EAT 下載；PACK 封裝存檔；其餘為停下來的狀態。 */
enum class JobState { WAIT, PARSE, EAT, PACK, PAUSE, VERIFY, FAIL, DONE;
    val active get() = this == PARSE || this == EAT || this == PACK
    val needsHelp get() = this == VERIFY || this == FAIL
}

/** 要下載成什麼。height 為 null 表示最佳畫質。 */
data class Choice(
    val kind: Kind = Kind.VIDEO, val height: Int? = 1080, val audio: String = "mp3",
    val subMode: SubMode = SubMode.SEPARATE, val langs: String = "zh,en",
) {
    val label get() = when (kind) {
        Kind.VIDEO -> height?.let { if (it >= 2160) "4K" else "${it}p" } ?: "最佳畫質"
        Kind.AUDIO -> audio.uppercase()
        Kind.SUBS -> "字幕"
    }
    fun json() = JSONObject().put("kind", kind.name).put("height", height ?: 0).put("audio", audio)
        .put("sub", subMode.name).put("langs", langs)
    companion object {
        fun of(o: JSONObject?) = if (o == null) Choice() else Choice(
            enumOr(o.optString("kind"), Kind.VIDEO), o.optInt("height").takeIf { it > 0 }, o.optString("audio", "mp3"),
            enumOr(o.optString("sub"), SubMode.SEPARATE), o.optString("langs", "zh,en"))
    }
}

data class SubRef(val url: String, val lang: String, val ext: String = "vtt")

/** 嗅探到的媒體：直接下載，不需要再解析網頁。 */
data class MediaRef(val url: String, val type: MediaType, val page: String, val headers: Map<String, String>,
                    val subs: List<SubRef> = emptyList()) {
    fun json() = JSONObject().put("url", url).put("type", type.name).put("page", page).put("headers", JSONObject(headers))
        .put("subs", JSONArray(subs.map { JSONObject().put("url", it.url).put("lang", it.lang).put("ext", it.ext) }))
    companion object {
        fun of(o: JSONObject?): MediaRef? = o?.let {
            val h = it.optJSONObject("headers") ?: JSONObject()
            MediaRef(it.getString("url"), enumOr(it.optString("type"), MediaType.FILE), it.optString("page"),
                h.keys().asSequence().associateWith { k -> h.getString(k) },
                it.optJSONArray("subs").objects().map { s -> SubRef(s.getString("url"), s.optString("lang", "und"), s.optString("ext", "vtt")) })
        }
    }
}
enum class MediaType(val label: String) { HLS("串流"), DASH("串流"), FILE("影片"), AUDIO("音訊") }

data class Job(
    val id: Long, val url: String, val title: String, val source: String, val choice: Choice,
    val state: JobState = JobState.WAIT, val pct: Float = 0f, val done: Long = 0, val total: Long = 0, val speed: Long = 0,
    val note: String = "", val custom: String? = null, val media: MediaRef? = null, val cellular: Boolean = false,
    val outputs: List<String> = emptyList(), val height: Int = 0, val seconds: Double = 0.0, val thumb: String? = null,
    val trySniff: Boolean = false, val made: Long = System.currentTimeMillis(),
    /** 還差幾段補不到；loose：使用者說缺幾段也沒關係，先存檔。 */
    val short: Int = 0, val loose: Boolean = false,
) {
    val name get() = custom ?: title
    fun json() = JSONObject().put("id", id).put("url", url).put("title", title).put("source", source).put("choice", choice.json())
        .put("state", state.name).put("pct", pct.toDouble()).put("done", done).put("total", total).put("note", note)
        .put("custom", custom).put("media", media?.json()).put("cellular", cellular).put("outputs", JSONArray(outputs))
        .put("height", height).put("seconds", seconds).put("thumb", thumb).put("trySniff", trySniff).put("made", made).put("short", short).put("loose", loose)
    companion object {
        fun of(o: JSONObject): Job {
            val st = enumOr(o.optString("state"), JobState.PAUSE)
            return Job(o.getLong("id"), o.getString("url"), o.optString("title"), o.optString("source"), Choice.of(o.optJSONObject("choice")),
                if (st.active) JobState.WAIT else st,   // 上次沒跑完的，打開 App 後接著排隊
                o.optDouble("pct", 0.0).toFloat(), o.optLong("done"), o.optLong("total"), 0, o.optString("note"),
                o.str("custom"), MediaRef.of(o.optJSONObject("media")), o.optBoolean("cellular"),
                o.optJSONArray("outputs").strings(), o.optInt("height"), o.optDouble("seconds", 0.0), o.str("thumb"),
                o.optBoolean("trySniff"), o.optLong("made"), o.optInt("short"), o.optBoolean("loose"))
        }
    }
}

/** 正在匯出或移動。 */
data class Transfer(val move: Boolean, val at: Int, val count: Int, val name: String, val pct: Int) { val label get() = "正在${if (move) "移動" else "匯出"} $at/$count" }

/** 片庫裡的一支。與佇列分開保存，移除佇列項目不會影響片庫。 */
data class LibItem(val uri: String, val title: String, val source: String, val label: String, val mime: String,
                   val size: Long, val seconds: Double, val page: String, val added: Long,
                   /** 一起存下的字幕檔；null 表示舊版下載的，沒有記錄。 */
                   val subs: List<String>? = null) {
    fun json() = JSONObject().put("uri", uri).put("title", title).put("source", source).put("label", label).put("mime", mime)
        .put("size", size).put("seconds", seconds).put("page", page).put("added", added).put("subs", subs?.let { JSONArray(it) })
    companion object {
        fun of(o: JSONObject) = LibItem(o.getString("uri"), o.optString("title"), o.optString("source"), o.optString("label"),
            o.optString("mime", "video/mp4"), o.optLong("size"), o.optDouble("seconds", 0.0), o.optString("page"), o.optLong("added"),
            o.optJSONArray("subs")?.strings())
    }
}

enum class Night(val label: String) { SYSTEM("跟隨系統"), ON("開"), OFF("關") }

data class Settings(
    val choice: Choice = Choice(), val parallel: Int = 2, val wifiOnly: Boolean = true, val clipboard: Boolean = true,
    val autoEat: Boolean = false, val night: Night = Night.SYSTEM, val folder: String? = null, val folderName: String? = null,
) {
    fun json() = JSONObject().put("choice", choice.json()).put("parallel", parallel).put("wifiOnly", wifiOnly)
        .put("clipboard", clipboard).put("autoEat", autoEat).put("night", night.name).put("folder", folder).put("folderName", folderName)
    companion object {
        fun of(o: JSONObject) = Settings(Choice.of(o.optJSONObject("choice")), o.optInt("parallel", 2).coerceIn(1, 4),
            o.optBoolean("wifiOnly", true), o.optBoolean("clipboard", true), o.optBoolean("autoEat"),
            enumOr(o.optString("night"), Night.SYSTEM), o.str("folder"), o.str("folderName"))
    }
}

inline fun <reified T : Enum<T>> enumOr(name: String?, or: T): T = enumValues<T>().firstOrNull { it.name == name } ?: or
fun JSONObject.str(key: String): String? = if (isNull(key)) null else optString(key).ifEmpty { null }
fun JSONArray?.objects(): List<JSONObject> = if (this == null) emptyList() else (0 until length()).mapNotNull { optJSONObject(it) }
fun JSONArray?.strings(): List<String> = if (this == null) emptyList() else (0 until length()).map { getString(it) }

fun sizeText(b: Long): String = when {
    b <= 0 -> "大小未知"
    b >= 1_000_000_000 -> "%.1f GB".format(b / 1e9)
    b >= 1_000_000 -> "${Math.round(b / 1e6)} MB"
    else -> "${maxOf(1, b / 1000)} KB"
}
fun clock(sec: Double): String { val s = sec.toLong(); return if (s >= 3600) "%d:%02d:%02d".format(s / 3600, s / 60 % 60, s % 60) else "%d:%02d".format(s / 60, s % 60) }

/** 給使用者看的錯誤。message 直接顯示在畫面上。 */
open class Trouble(message: String, val trySniff: Boolean = false, cause: Throwable? = null) : Exception(message, cause)
class NeedVerify(val page: String) : Trouble("這個網站想確認你是真人")
