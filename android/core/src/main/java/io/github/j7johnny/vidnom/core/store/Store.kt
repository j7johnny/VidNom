package io.github.j7johnny.vidnom.core.store

import android.content.Context
import android.util.AtomicFile
import android.util.Log
import io.github.j7johnny.vidnom.core.*
import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener
import java.io.File

/** 佇列、片庫、設定各存一個 JSON 檔；AtomicFile 確保寫到一半斷電也不會壞。 */
class Store(app: Context) {
    private val dir = app.filesDir
    val logs = File(dir, "logs").apply { mkdirs() }
    /** 下載中的分段放在外部私有空間，解除安裝時會一起清掉。 */
    val parts: File = File(app.getExternalFilesDir(null) ?: dir, "parts").apply { mkdirs() }

    private fun read(name: String): Any? = AtomicFile(File(dir, name)).let { f -> if (!f.baseFile.exists()) null else runCatching { JSONTokener(f.readFully().decodeToString()).nextValue() }.onFailure { Log.w("VidNom", "讀取 $name 失敗", it) }.getOrNull() }
    @Synchronized private fun write(name: String, text: String) { val f = AtomicFile(File(dir, name)); val o = f.startWrite(); try { o.write(text.toByteArray()); f.finishWrite(o) } catch (e: Exception) { f.failWrite(o); Log.w("VidNom", "寫入 $name 失敗", e) } }

    fun jobs(): List<Job> = (read("jobs.json") as? JSONArray).objects().mapNotNull { runCatching { Job.of(it) }.getOrNull() }
    fun save(l: List<Job>) = write("jobs.json", JSONArray(l.map { it.json() }).toString())
    fun library(): List<LibItem> = (read("library.json") as? JSONArray).objects().mapNotNull { runCatching { LibItem.of(it) }.getOrNull() }
    fun saveLibrary(l: List<LibItem>) = write("library.json", JSONArray(l.map { it.json() }).toString())
    fun settings(): Settings = (read("settings.json") as? JSONObject)?.let { runCatching { Settings.of(it) }.getOrNull() } ?: Settings()
    fun save(s: Settings) = write("settings.json", s.json().toString())

    private fun logFile(id: Long) = File(logs, "$id.txt")
    fun log(id: Long, line: String) = synchronized(logs) { runCatching { val f = logFile(id); if (f.length() < 300_000) f.appendText("%tT  %s\n".format(System.currentTimeMillis(), line)) }; Unit }
    fun readLog(id: Long) = runCatching { logFile(id).readText() }.getOrDefault("")
    fun forget(id: Long) { logFile(id).delete(); File(parts, "$id").deleteRecursively() }
    fun work(id: Long) = File(parts, "$id").apply { mkdirs() }
}
