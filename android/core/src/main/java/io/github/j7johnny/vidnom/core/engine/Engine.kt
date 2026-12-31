package io.github.j7johnny.vidnom.core.engine

import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.link.*
import java.io.File

/** 解析與下載引擎。完整版由 engine-full（yt-dlp）實作；核心只認得這個介面。 */
interface Engine {
    val name: String
    suspend fun version(): String?
    /** 更新到最新版，回傳新版本。 */
    suspend fun update(): String
    suspend fun probe(url: String): Probe
    suspend fun playlist(url: String): List<Entry>
    /** 下載到 task.dir；取消協程必須停止下載並保留可續傳的檔案。 */
    suspend fun fetch(task: FetchTask, on: (Tick) -> Unit, log: (String) -> Unit)
}

/** 把下載好的分段或音軌封裝成一個檔案，不重新壓縮影像。 */
interface Packer {
    suspend fun pack(video: File, audio: File?, subs: List<Pair<File, String>>, out: File, log: (String) -> Unit)
    suspend fun toAudio(input: File, out: File, log: (String) -> Unit)
}

data class Probe(val title: String, val seconds: Double, val thumb: String?, val heights: Map<Int, Long>, val audioSize: Long, val langs: List<String>)
data class Entry(val url: String, val title: String, val seconds: Double)
data class FetchTask(val url: String, val choice: Choice, val dir: File, val headers: Map<String, String> = emptyMap(), val cookies: String? = null)
/** 進度回報；null 表示這次沒有新資訊。 */
data class Tick(val pct: Float? = null, val done: Long = 0, val total: Long = 0, val speed: Long = 0, val title: String? = null,
                val seconds: Double = 0.0, val thumb: String? = null, val height: Int = 0, val packing: Boolean = false)

/** 一個發行版本的組成。GitHub 完整版與日後的其他版本只差在這裡填什麼。 */
class Edition(val name: String, val about: String, val engine: Engine?, val packer: Packer, val rules: Rules, knownSites: String, blocked: Set<String> = emptySet()) {
    val recognizer = Recognizer(rules, knownSites, blocked)
}
interface EditionHost { val kitchen: io.github.j7johnny.vidnom.core.queue.Kitchen }
