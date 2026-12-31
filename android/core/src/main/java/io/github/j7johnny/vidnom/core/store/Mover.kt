package io.github.j7johnny.vidnom.core.store

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.MediaStore
import android.provider.OpenableColumns
import io.github.j7johnny.vidnom.core.LibItem
import io.github.j7johnny.vidnom.core.Trouble
import kotlinx.coroutines.*
import java.io.FileOutputStream

/** 字幕檔名與影片檔名的對應。系統遇到重複檔名會自己加「 (1)」，而且影片和字幕各加各的。 */
object SubNames {
    private val NUM = Regex(""" \(\d+\)$""")
    private val TAIL = Regex("""\.([A-Za-z0-9-]+)( \(\d+\))?\.srt$""")
    fun tag(name: String) = TAIL.find(name)?.groupValues?.get(1) ?: "und"
    /** 這個字幕是不是這支影片的。 */
    fun belongs(video: String, sub: String): Boolean {
        val m = TAIL.find(sub) ?: return false; val base = video.substringBeforeLast('.'); val head = sub.substring(0, m.range.first)
        val num = NUM.find(base)?.value.orEmpty()
        return head == base && m.groupValues[2].isEmpty() || num.isNotEmpty() && head == base.removeSuffix(num) && m.groupValues[2] == num
    }
    /** 在目的地不會撞名的一組檔名：第一個是影片，後面依序是字幕。 */
    fun fresh(video: String, tags: List<String>, taken: Set<String>): List<String> {
        val base = video.substringBeforeLast('.'); val ext = video.substringAfterLast('.', "mp4"); val used = taken.mapTo(HashSet()) { it.lowercase() }
        val marks = tags.mapIndexed { i, t -> val n = tags.take(i).count { it == t }; if (n == 0) t else "$t-${n + 1}" }
        var n = 0
        while (true) { val b = if (n == 0) base else "$base ($n)"; val l = listOf("$b.$ext") + marks.map { "$b.$it.srt" }; if (l.none { it.lowercase() in used }) return l; n++ }
    }
}

/** 把影片和它的字幕一起複製到使用者選的資料夾。 */
class Mover(private val app: Context, private val exporter: Exporter) {
    private val cr get() = app.contentResolver
    private val storage = "com.android.externalstorage.documents"

    fun name(uri: String): String? = one(Uri.parse(uri), OpenableColumns.DISPLAY_NAME)
    private fun one(u: Uri, col: String): String? = runCatching { cr.query(u, arrayOf(col), null, null, null)?.use { if (it.moveToFirst() && !it.isNull(0)) it.getString(0) else null } }.getOrNull()
    private fun children(tree: Uri, dir: String): List<Pair<String, String>> = runCatching {
        cr.query(DocumentsContract.buildChildDocumentsUriUsingTree(tree, dir), arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME), null, null, null)?.use { c -> buildList { while (c.moveToNext()) add(c.getString(0) to c.getString(1).orEmpty()) } } }.getOrNull().orEmpty()
    private fun parent(doc: String) = if ('/' in doc) doc.substringBeforeLast('/') else doc.substringBefore(':') + ":"

    /** 檔案所在的資料夾，寫成「primary:Download/VidNom」的樣子；看不出來時是 null。 */
    private fun place(uri: String): String? = Uri.parse(uri).let { u -> when {
        DocumentsContract.isDocumentUri(app, u) -> if (u.authority == storage) parent(DocumentsContract.getDocumentId(u)) else null
        else -> one(u, MediaStore.MediaColumns.RELATIVE_PATH)?.let { "primary:" + it.trimEnd('/') } } }
    fun inside(v: LibItem, tree: Uri) = tree.authority == storage && place(v.uri).equals(DocumentsContract.getTreeDocumentId(tree).trimEnd('/'), true)

    /** 這支影片的字幕檔。舊版沒有記下來，就到同一個資料夾照檔名找。 */
    fun subs(v: LibItem): List<String> {
        v.subs?.let { l -> return l.filter(exporter::exists) }
        val video = name(v.uri) ?: return emptyList(); val u = Uri.parse(v.uri)
        if (DocumentsContract.isDocumentUri(app, u)) { if (u.authority != storage) return emptyList()
            return children(u, parent(DocumentsContract.getDocumentId(u))).filter { SubNames.belongs(video, it.second) }.map { DocumentsContract.buildDocumentUriUsingTree(u, it.first).toString() } }
        val path = one(u, MediaStore.MediaColumns.RELATIVE_PATH) ?: return emptyList(); val all = MediaStore.Downloads.EXTERNAL_CONTENT_URI
        return runCatching { cr.query(all, arrayOf(MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME), "${MediaStore.MediaColumns.RELATIVE_PATH}=?", arrayOf(path), null)?.use { c ->
            buildList { while (c.moveToNext()) if (SubNames.belongs(video, c.getString(1).orEmpty())) add(android.content.ContentUris.withAppendedId(all, c.getLong(0)).toString()) } } }.getOrNull().orEmpty()
    }

    /** 複製影片和字幕，全部成功才算數；中途失敗會把已複製的清掉。回傳新位置。 */
    suspend fun copy(v: LibItem, subs: List<String>, tree: Uri, add: (Int) -> Unit): LibItem = withContext(Dispatchers.IO) {
        val video = name(v.uri) ?: throw Trouble("檔案已經不在了"); val id = DocumentsContract.getTreeDocumentId(tree); val dir = DocumentsContract.buildDocumentUriUsingTree(tree, id)
        val names = SubNames.fresh(video, subs.map { SubNames.tag(name(it).orEmpty()) }, children(tree, id).mapTo(HashSet()) { it.second })
        val made = ArrayList<Uri>()
        try {
            (listOf(v.uri) + subs).forEachIndexed { i, from ->
                val mime = if (i == 0) v.mime else Exporter.mimeOf("srt")
                val to = runCatching { DocumentsContract.createDocument(cr, dir, mime, names[i]) }.getOrNull() ?: throw Trouble("這個資料夾不能寫入，請換一個"); made += to
                var n = 0L
                cr.openInputStream(Uri.parse(from))!!.use { src -> cr.openFileDescriptor(to, "w")!!.use { fd -> FileOutputStream(fd.fileDescriptor).use { out ->
                    val b = ByteArray(1 shl 18); while (true) { ensureActive(); val r = src.read(b); if (r < 0) break; out.write(b, 0, r); n += r; add(r) }
                    out.flush(); runCatching { fd.fileDescriptor.sync() } } } }   // 雲端資料夾不支援 sync
                // 原檔之後可能會刪除，所以一定要先確認大小相同
                val want = size(Uri.parse(from)); val got = size(to)
                if (want >= 0 && n != want || got >= 0 && got != n) throw Trouble("複製不完整，原檔沒有更動")
            }
        } catch (e: Throwable) {
            withContext(NonCancellable) { made.forEach { u -> runCatching { DocumentsContract.deleteDocument(cr, u) } } }
            throw if (e is CancellationException || e is Trouble) e else Trouble(if ("ENOSPC" in e.message.orEmpty()) "目的地空間不足" else "複製失敗，原檔沒有更動", cause = e)
        }
        v.copy(uri = made[0].toString(), subs = made.drop(1).map { it.toString() })
    }
    private fun size(u: Uri) = runCatching { cr.openFileDescriptor(u, "r")!!.use { it.statSize } }.getOrDefault(-1)
}
