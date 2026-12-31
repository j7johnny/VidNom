package io.github.j7johnny.vidnom.core.queue

import android.Manifest
import android.app.*
import android.content.*
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.widget.RemoteViews
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.Job
import io.github.j7johnny.vidnom.core.engine.EditionHost
import io.github.j7johnny.vidnom.core.ui.Art
import io.github.j7johnny.vidnom.core.ui.Mood
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*

/** 有東西在下載或排隊時讓 App 留在背景；全部停下就結束。 */
class EatService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val kitchen get() = (application as EditionHost).kitchen
    private var cpu: PowerManager.WakeLock? = null; private var wifi: WifiManager.WifiLock? = null
    override fun onBind(i: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate(); Notes.channels(this)
        ServiceCompat.startForeground(this, Notes.PROGRESS, Notes.progress(this, kitchen), if (Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC else 0)
        cpu = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "VidNom:eat").apply { setReferenceCounted(false) }
        @Suppress("DEPRECATION") run { wifi = getSystemService(WifiManager::class.java).createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "VidNom:eat").apply { setReferenceCounted(false) } }
        scope.launch {
            combine(kitchen.jobs, kitchen.transfer) { l, t -> l to t }.collect { (l, t) ->
                val act = l.any { it.state.active } || t != null
                if (act) { cpu?.acquire(10 * 60_000L); wifi?.acquire() } else { cpu?.release(); wifi?.release() }
                if (!act && l.none { it.state == JobState.WAIT }) { delay(800); if (kitchen.transfer.value == null && kitchen.jobs.value.none { it.state.active || it.state == JobState.WAIT }) { stopSelf(); return@collect } }
                Notes.post(this@EatService, Notes.PROGRESS, Notes.progress(this@EatService, kitchen)); delay(1000)
            }
        }
    }
    override fun onStartCommand(i: Intent?, f: Int, id: Int): Int { if (i?.action == PAUSE) kitchen.pauseAll(); return START_NOT_STICKY }
    /** Android 15 起每天約 6 小時的上限到了：必須馬上停下。 */
    override fun onTimeout(startId: Int, fgsType: Int) { kitchen.pauseAll("系統限制背景下載時間，打開 App 就能接著吃"); kitchen.cancelTransfer(); stopSelf() }
    override fun onDestroy() { cpu?.release(); wifi?.release(); scope.cancel(); ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE); super.onDestroy() }

    companion object {
        const val PAUSE = "pause"
        fun start(c: Context) { try { ContextCompat.startForegroundService(c, Intent(c, EatService::class.java)) } catch (e: IllegalStateException) { /* 在背景時系統不允許啟動；下次打開 App 會接續 */ } }
    }
}

object Notes {
    const val PROGRESS = 1; private const val EAT = "eat"; private const val DONE = "done"; private const val HELP = "help"
    const val OPEN_JOB = "job"; const val OPEN_VERIFY = "verify"

    fun channels(c: Context) = c.getSystemService(NotificationManager::class.java).createNotificationChannels(listOf(
        NotificationChannel(EAT, "下載進度", NotificationManager.IMPORTANCE_LOW), NotificationChannel(DONE, "吃完了", NotificationManager.IMPORTANCE_DEFAULT),
        NotificationChannel(HELP, "需要你幫忙", NotificationManager.IMPORTANCE_HIGH)))

    fun post(c: Context, id: Int, n: Notification) { if (Build.VERSION.SDK_INT < 33 || ContextCompat.checkSelfPermission(c, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) NotificationManagerCompat.from(c).notify(id, n) }
    private fun app(c: Context, key: String? = null, id: Long = 0): PendingIntent = PendingIntent.getActivity(c, (id % 100_000_000).toInt() * 2 + (if (key == OPEN_VERIFY) 1 else 0),
        c.packageManager.getLaunchIntentForPackage(c.packageName)!!.setPackage(null).apply { key?.let { putExtra(it, id) }; addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP) }, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    fun progress(c: Context, k: Kitchen): Notification {
        val l = k.jobs.value; val act = l.filter { it.state.active }; val pct = overall(l); val waiting = l.firstOrNull { it.state == JobState.WAIT }
        val carry = k.transfer.value
        val title = if (act.isNotEmpty()) "正在吃 ${act.size} 支影片" else carry?.label ?: "先休息一下"
        val text = if (act.isEmpty() && carry != null) "${carry.pct}%，${carry.name}" else if (act.isNotEmpty()) "$pct%" + etaText(act).let { if (it.isEmpty()) "" else "，$it" } else waiting?.let(k::waitText).orEmpty()
        val dark = c.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK == Configuration.UI_MODE_NIGHT_YES; val dp = c.resources.displayMetrics.density
        val v = RemoteViews(c.packageName, R.layout.note_progress).apply { setTextViewText(R.id.title, title); setTextViewText(R.id.text, text)
            setImageViewBitmap(R.id.bar, Art.snakeBitmap((300 * dp).toInt(), (34 * dp).toInt(), pct.toFloat(), if (act.isEmpty()) Mood.SLEEP else Mood.EATING, dark, dp)) }
        return NotificationCompat.Builder(c, EAT).setSmallIcon(R.drawable.ic_note).setColor(Art.ORANGE).setContentTitle(title).setContentText(text)
            .setStyle(NotificationCompat.DecoratedCustomViewStyle()).setCustomBigContentView(v).setProgress(100, pct, act.isNotEmpty() && pct == 0)
            .setOngoing(true).setOnlyAlertOnce(true).setSilent(true).setContentIntent(app(c)).setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .addAction(0, "全部暫停", PendingIntent.getService(c, 0, Intent(c, EatService::class.java).setAction(EatService.PAUSE), PendingIntent.FLAG_IMMUTABLE)).build()
    }

    fun event(c: Context, j: Job) {
        channels(c); val id = (j.id % 1_000_000_000).toInt() + 10
        val (ch, mood) = when (j.state) { JobState.DONE -> DONE to Mood.FULL; JobState.VERIFY -> HELP to Mood.ASK; JobState.FAIL -> HELP to Mood.SICK; else -> return }
        val b = NotificationCompat.Builder(c, ch).setSmallIcon(R.drawable.ic_note).setColor(Art.ORANGE).setLargeIcon(Art.monsterBitmap(192, mood)).setAutoCancel(true)
        when (j.state) {
            JobState.DONE -> { b.setContentTitle("${j.name} 吃完了").setContentText("${doneLabel(j)}，${sizeText(j.total)}").apply { if (j.note.isNotEmpty()) setStyle(NotificationCompat.BigTextStyle().bigText("${doneLabel(j)}，${sizeText(j.total)}\n${j.note}")) }.setContentIntent(app(c, OPEN_JOB, j.id))
                j.outputs.firstOrNull()?.takeIf { j.choice.kind != Kind.SUBS }?.let { u -> val m = c.contentResolver.getType(Uri.parse(u)) ?: "video/*"
                    fun go(i: Intent, n: Int) = PendingIntent.getActivity(c, id * 2 + n, i, PendingIntent.FLAG_IMMUTABLE)
                    b.addAction(0, "播放", go(play(u, m), 0)).addAction(0, "分享", go(share(u, m), 1)) } }
            JobState.VERIFY -> b.setContentTitle("網站想確認你是真人").setContentText("${j.name} 先停在 ${j.pct.toInt()}%").setContentIntent(app(c, OPEN_VERIFY, j.id)).addAction(0, "去驗證", app(c, OPEN_VERIFY, j.id))
            else -> b.setContentTitle("${j.name} 停下來了").setContentText(j.note).setStyle(NotificationCompat.BigTextStyle().bigText(j.note)).setContentIntent(app(c, OPEN_JOB, j.id))
        }
        post(c, id, b.build())
    }
    fun play(uri: String, mime: String): Intent = Intent(Intent.ACTION_VIEW).setDataAndType(Uri.parse(uri), mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
    fun share(uri: String, mime: String): Intent = Intent.createChooser(Intent(Intent.ACTION_SEND).setType(mime).putExtra(Intent.EXTRA_STREAM, Uri.parse(uri)).apply { clipData = ClipData.newRawUri("", Uri.parse(uri)) }.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION), null).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
}

fun doneLabel(j: Job) = when { j.choice.kind == Kind.VIDEO && j.height > 0 -> if (j.height >= 2160) "4K" else "${j.height}p"; else -> j.choice.label }
/** 整體進度：依檔案大小加權，還不知道大小的當作一般大小；暫停的也算，數字才不會跳。 */
fun overall(l: List<Job>): Int { val a = l.filter { it.state.active || it.state == JobState.PAUSE || it.state == JobState.WAIT }; if (a.isEmpty()) return 100
    val known = a.filter { it.total > 0 }.map { it.total }; val typical = if (known.isEmpty()) 1L else known.average().toLong(); fun w(j: Job) = (if (j.total > 0) j.total else typical).toDouble()
    return (a.sumOf { it.pct * w(it) } / a.sumOf(::w)).toInt().coerceIn(0, 99) }
fun etaText(act: List<Job>): String { val sp = act.sumOf { it.speed }; val left = act.sumOf { (it.total - it.done).coerceAtLeast(0) }; if (sp <= 0 || left <= 0) return ""
    val s = left / sp; return if (s < 60) "不到 1 分鐘" else if (s < 3600) "約 ${s / 60 + 1} 分鐘吃完" else "約 ${s / 3600} 小時 ${s / 60 % 60} 分吃完" }
