package io.github.j7johnny.vidnom.core.store

import android.content.ContentValues
import android.content.Context
import android.media.MediaExtractor
import android.media.MediaFormat
import android.net.Uri
import android.os.Environment
import android.provider.DocumentsContract
import android.provider.MediaStore
import io.github.j7johnny.vidnom.core.Trouble
import kotlinx.coroutines.*
import java.io.File
import java.io.OutputStream

/** 把完成的檔案放到使用者看得到的地方：預設「下載/VidNom」，或自己選的資料夾。 */
class Exporter(private val app: Context) {
    private val files get() = MediaStore.Downloads.EXTERNAL_CONTENT_URI

    suspend fun save(f: File, name: String, folder: String?): Uri = withContext(Dispatchers.IO) {
        val mime = mimeOf(f.extension)
        if (folder != null) return@withContext toFolder(f, "$name.${f.extension}", mime, Uri.parse(folder))
        val v = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, "$name.${f.extension}"); put(MediaStore.MediaColumns.MIME_TYPE, mime)
            put(MediaStore.MediaColumns.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/VidNom"); put(MediaStore.MediaColumns.IS_PENDING, 1)
        }
        val cr = app.contentResolver
        val u = cr.insert(files, v) ?: throw Trouble("無法寫入下載資料夾")
        try { cr.openOutputStream(u)!!.use { copy(f, it) }; cr.update(u, ContentValues().apply { put(MediaStore.MediaColumns.IS_PENDING, 0) }, null, null); u }
        catch (e: Throwable) { cr.delete(u, null, null); throw spaceOr(e) }
    }
    private suspend fun toFolder(f: File, name: String, mime: String, tree: Uri): Uri {
        val dir = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree))
        val u = runCatching { DocumentsContract.createDocument(app.contentResolver, dir, mime, name) }.getOrNull() ?: throw Trouble("選的資料夾不能寫入了，請到設定重新選一次")
        try { app.contentResolver.openOutputStream(u)!!.use { copy(f, it) }; return u } catch (e: Throwable) { runCatching { DocumentsContract.deleteDocument(app.contentResolver, u) }; throw spaceOr(e) }
    }
    private suspend fun copy(f: File, out: OutputStream) = f.inputStream().use { i -> val b = ByteArray(1 shl 18); while (true) { currentCoroutineContext().ensureActive(); val n = i.read(b); if (n < 0) break; out.write(b, 0, n) } }
    private fun spaceOr(e: Throwable) = if (e is CancellationException || e is Trouble) e else Trouble(if ("ENOSPC" in e.message.orEmpty()) "手機空間不足" else "存檔失敗，請確認手機空間", cause = e)

    fun exists(uri: String) = runCatching { app.contentResolver.openFileDescriptor(Uri.parse(uri), "r")!!.close(); true }.getOrDefault(false)
    /** 確定不在了。隨身碟或記憶卡只是拔掉時不算。 */
    fun gone(uri: String): Boolean { if (exists(uri)) return false; val u = Uri.parse(uri); if (!DocumentsContract.isDocumentUri(app, u)) return true
        return runCatching { app.contentResolver.query(DocumentsContract.buildDocumentUriUsingTree(u, DocumentsContract.getTreeDocumentId(u)), null, null, null, null)!!.use { it.count > 0 } }.getOrDefault(false) }
    fun delete(uri: String): Boolean = Uri.parse(uri).let { u -> runCatching { if (DocumentsContract.isDocumentUri(app, u)) DocumentsContract.deleteDocument(app.contentResolver, u) else app.contentResolver.delete(u, null, null) > 0 }.getOrDefault(false) }

    /** 確認成品真的有影像（或聲音）；回傳高度與秒數。 */
    fun inspect(f: File): Triple<Int, Double, Boolean> {
        val x = MediaExtractor()
        try { x.setDataSource(f.path)
            var h = 0; var sec = 0.0; var any = false
            for (i in 0 until x.trackCount) { val t = x.getTrackFormat(i); val m = t.getString(MediaFormat.KEY_MIME).orEmpty()
                if (t.containsKey(MediaFormat.KEY_DURATION)) sec = maxOf(sec, t.getLong(MediaFormat.KEY_DURATION) / 1e6)
                if (m.startsWith("video/")) { any = true; h = minOf(t.getInteger(MediaFormat.KEY_HEIGHT), t.getInteger(MediaFormat.KEY_WIDTH)) } }
            return Triple(h, sec, any)
        } finally { x.release() }
    }
    companion object { fun mimeOf(ext: String) = when (ext.lowercase()) { "mp4", "m4v" -> "video/mp4"; "mkv" -> "video/x-matroska"; "webm" -> "video/webm"; "mov" -> "video/quicktime"; "mp3" -> "audio/mpeg"; "m4a" -> "audio/mp4"; "srt" -> "application/x-subrip"; else -> "application/octet-stream" } }
}
