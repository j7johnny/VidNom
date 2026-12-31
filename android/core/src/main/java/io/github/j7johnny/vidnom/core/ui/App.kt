package io.github.j7johnny.vidnom.core.ui

import android.Manifest
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.DocumentsContract
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.selection.selectable
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.lifecycleScope
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.engine.EditionHost
import io.github.j7johnny.vidnom.core.engine.Entry
import io.github.j7johnny.vidnom.core.link.*
import io.github.j7johnny.vidnom.core.queue.*
import io.github.j7johnny.vidnom.core.web.Scent
import kotlinx.coroutines.launch

enum class Tab(val label: String) { HOME("下載"), SNIFF("嗅探"), LIB("片庫"), SET("設定") }

/** 目前打開的面板。 */
sealed interface Sheet {
    data class Add(val links: List<Link>, val job: Job? = null) : Sheet
    data object Found : Sheet
    data class Detail(val id: Long) : Sheet
    data class Log(val id: Long) : Sheet
    data class Lists(val link: Link, val choice: Choice) : Sheet
    data class Item(val item: LibItem) : Sheet
}
/** 用行動數據時先問；回答後才加入。 */
class Ask(val go: (cellular: Boolean) -> Unit)

class Ui(private val act: MainActivity, val kitchen: Kitchen) {
    var tab by mutableStateOf(Tab.HOME); var sheet by mutableStateOf<Sheet?>(null); var text by mutableStateOf(""); var ask by mutableStateOf<Ask?>(null)
    val snack = SnackbarHostState()
    val browser = Browser(act, kitchen.edition.rules, act.lifecycleScope) { h -> val n = kitchen.verified(h); if (n > 0) { tab = Tab.HOME; say("驗證完成，接著吃") } }
    private val clip = act.getSystemService(ClipboardManager::class.java); private val prefs = act.getSharedPreferences("ui", Context.MODE_PRIVATE)
    val rec get() = kitchen.edition.recognizer

    fun say(s: String, action: String? = null, then: () -> Unit = {}) { act.lifecycleScope.launch { snack.currentSnackbarData?.dismiss(); if (snack.showSnackbar(s, action, duration = SnackbarDuration.Short) == SnackbarResult.ActionPerformed) then() } }
    fun clipText() = clip.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(act)?.toString().orEmpty()

    /** 打開 App 時帶入剛複製的連結；同一份剪貼簿只看一次。 */
    fun peek() {
        if (!kitchen.settings.value.clipboard || tab != Tab.HOME || text.isNotEmpty() || sheet != null) return
        val d = clip.primaryClipDescription ?: return; if (!d.hasMimeType(ClipDescription.MIMETYPE_TEXT_PLAIN) && !d.hasMimeType(ClipDescription.MIMETYPE_TEXT_HTML)) return
        if (d.timestamp == prefs.getLong("clip", 0)) return
        if (Build.VERSION.SDK_INT >= 31 && d.classificationStatus == ClipDescription.CLASSIFICATION_COMPLETE && d.getConfidenceScore(android.view.textclassifier.TextClassifier.TYPE_URL) < .3f) return
        prefs.edit().putLong("clip", d.timestamp).apply(); val t = clipText(); if (rec.look(t).links.isNotEmpty()) paste(t)
    }
    fun paste(t: String) { val k = rec.look(t); if (k.links.isEmpty()) { say("剪貼簿裡沒有影片連結"); return }
        text = if (k.links.size == 1) k.links[0].url else k.links.joinToString(" ") { it.url }; if (kitchen.settings.value.autoEat && k.known.isNotEmpty()) go() }

    /** 輸入列的主要按鈕：沒內容就貼上，認得就開吃，不認得就去嗅探。 */
    fun go() {
        val k = rec.look(text)
        when { k.links.isEmpty() -> paste(clipText())
            k.known.isNotEmpty() -> { eat(k.known, kitchen.settings.value.choice); text = k.unknown.joinToString(" ") { it.url } }
            else -> { sniff(k.unknown[0].url); text = k.unknown.drop(1).joinToString(" ") { it.url } } }
    }
    fun sniff(url: String?) { sheet = null; tab = Tab.SNIFF; url?.let(browser::go) }
    fun eat(l: List<Link>, c: Choice, name: String? = null) {
        val (lists, single) = l.partition { rec.listKind(it.url) != ListKind.NONE }
        if (single.isNotEmpty()) careful { cell -> single.forEach { kitchen.add(it.url, c, cellular = cell, name = name.takeIf { l.size == 1 }) } }
        lists.firstOrNull()?.let { sheet = Sheet.Lists(it, c) } ?: run { sheet = null }
        tab = Tab.HOME
    }
    fun eatList(e: List<Entry>, c: Choice) { sheet = null; careful { cell -> kitchen.addAll(e, c, cellular = cell) } }
    fun eatFound(l: List<Pair<String, Scent>>) {
        sheet = null; val c = kitchen.settings.value.choice; val page = browser.url; val rule = kitchen.edition.rules.of(page.host())
        careful { cell ->
            if (rule?.tokenSession == true) kitchen.add(page, c, cellular = cell)   // 授權很快過期，改由背景播放器持續續約
            else l.forEach { (t, s) -> kitchen.add(s.url, if (s.type == MediaType.AUDIO && c.kind == Kind.VIDEO) c.copy(subMode = SubMode.NONE) else c, t, "嗅探", MediaRef(s.url, s.type, s.page, s.headers, browser.nose.subs.value), cell) } }
        tab = Tab.HOME
    }
    private fun careful(f: (Boolean) -> Unit) { act.askNotes(); if (kitchen.metered && kitchen.settings.value.wifiOnly) ask = Ask(f) else f(false) }
    fun verify(j: Job) { sheet = null; tab = Tab.SNIFF; browser.verify(j.url) }
    fun play(uri: String, mime: String) = launch(Notes.play(uri, mime))
    fun share(uri: String, mime: String) = launch(Notes.share(uri, mime))
    private fun launch(i: Intent) = try { act.startActivity(i) } catch (e: Exception) { say("手機上沒有可以開啟這個檔案的 App") }
    fun pickFolder() = act.pick.launch(null)
    /** 選資料夾，把影片和字幕一起匯出或移動過去。 */
    fun carry(l: List<LibItem>, move: Boolean) { if (l.isEmpty()) return; if (kitchen.transfer.value != null) { say("還有檔案正在搬，等它結束再試"); return }
        sheet = null; act.askNotes(); MainActivity.cargo = l to move; say(if (move) "選要移動到哪個資料夾" else "選要匯出到哪個資料夾"); try { act.dest.launch(null) } catch (e: Exception) { say("這支手機沒有可以選資料夾的 App") } }
    fun redo(j: Job) { sheet = Sheet.Add(listOf(Link(j.url, j.url.host(), j.source)), j) }
}
fun String.host() = runCatching { Uri.parse(this).host }.getOrNull().orEmpty()

class MainActivity : ComponentActivity() {
    private lateinit var ui: Ui; private val kitchen get() = (application as EditionHost).kitchen
    private val notes = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}
    internal val pick = registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { u -> if (u != null) {
        contentResolver.takePersistableUriPermission(u, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
        val name = DocumentsContract.getTreeDocumentId(u).substringAfterLast(':').ifEmpty { "手機儲存空間" }; kitchen.set { it.copy(folder = u.toString(), folderName = name) } } }
    internal val dest = registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { u -> val c = cargo; cargo = null; if (u != null && c != null) {
        contentResolver.takePersistableUriPermission(u, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)   // 移動後還要從這裡播放
        kitchen.transfer(c.first, u, DocumentsContract.getTreeDocumentId(u).substringAfterLast(':').ifEmpty { "手機儲存空間" }, c.second) } }
    private var asked = false
    fun askNotes() { if (Build.VERSION.SDK_INT >= 33 && !asked && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED) { asked = true; notes.launch(Manifest.permission.POST_NOTIFICATIONS) } }

    override fun onCreate(b: Bundle?) {
        super.onCreate(b); enableEdgeToEdge(); ui = Ui(this, kitchen); if (b == null) take(intent)
        setContent { val s by kitchen.settings.collectAsState(); val dark = when (s.night) { Night.ON -> true; Night.OFF -> false; else -> isSystemInDarkTheme() }
            LaunchedEffect(dark) { val st = if (dark) SystemBarStyle.dark(0) else SystemBarStyle.light(0, 0); enableEdgeToEdge(st, st); if (Build.VERSION.SDK_INT >= 29) window.isNavigationBarContrastEnforced = false }
            VidNomTheme(dark) { AppScreen(ui) } }
    }
    override fun onNewIntent(i: Intent) { super.onNewIntent(i); take(i) }
    private fun take(i: Intent) {
        i.getLongExtra(Notes.OPEN_VERIFY, 0).takeIf { it > 0 }?.let { id -> kitchen.jobs.value.firstOrNull { it.id == id && it.state == JobState.VERIFY }?.let(ui::verify) }
        i.getLongExtra(Notes.OPEN_JOB, 0).takeIf { it > 0 }?.let { ui.tab = Tab.HOME; ui.sheet = Sheet.Detail(it) }
        i.getStringExtra(SNIFF)?.let(ui::sniff)
        i.getStringExtra(FORMAT)?.let { t -> ui.tab = Tab.HOME; ui.rec.look(t).known.takeIf { it.isNotEmpty() }?.let { l -> ui.sheet = Sheet.Add(l) } }
    }
    override fun onStart() { super.onStart(); kitchen.open(); ui.browser.show(ui.tab == Tab.SNIFF) }
    override fun onStop() { ui.browser.show(false); super.onStop() }
    override fun onWindowFocusChanged(has: Boolean) { super.onWindowFocusChanged(has); if (has) ui.peek() }   // Android 10 起取得焦點後才能讀剪貼簿
    override fun onDestroy() { ui.browser.close(); super.onDestroy() }
    companion object { /** 等使用者選好資料夾。 */ internal var cargo: Pair<List<LibItem>, Boolean>? = null; const val SNIFF = "sniff"; const val FORMAT = "format" }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable fun AppScreen(ui: Ui) {
    val p = LocalPal.current; val k = ui.kitchen
    LaunchedEffect(ui.tab) { ui.browser.show(ui.tab == Tab.SNIFF) }
    LaunchedEffect(Unit) { k.said.collect { ui.say(it) } }
    BackHandler(ui.tab != Tab.HOME) { if (ui.tab != Tab.SNIFF || !ui.browser.back()) ui.tab = Tab.HOME }
    Scaffold(containerColor = p.bg, contentWindowInsets = WindowInsets(0), snackbarHost = { SnackbarHost(ui.snack) }, bottomBar = { if (!WindowInsets.isImeVisibleCompat()) NavBar(ui) }) { pad ->
        Box(Modifier.padding(pad).fillMaxSize().statusBarsPadding().displayCutoutPadding().imePadding().wrapContentWidth().widthIn(max = if (ui.tab == Tab.SNIFF) 2000.dp else 640.dp)) {
            when (ui.tab) { Tab.HOME -> HomeScreen(ui); Tab.SNIFF -> SniffScreen(ui); Tab.LIB -> LibraryScreen(ui); Tab.SET -> SettingsScreen(ui) } } }
    ui.sheet?.let { s ->
        ModalBottomSheet({ ui.sheet = null }, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true), containerColor = p.bg, contentColor = p.ink, scrimColor = androidx.compose.ui.graphics.Color(0x8F241812),
            shape = RoundedCornerShape(topStart = 30.dp, topEnd = 30.dp), dragHandle = { Box(Modifier.padding(vertical = 10.dp).size(44.dp, 5.dp).clip(RoundedCornerShape(3.dp)).background(p.line)) }) {
            Column(Modifier.padding(horizontal = 20.dp).padding(bottom = 16.dp)) {
                when (s) { is Sheet.Add -> AddSheet(ui, s.links, s.job); Sheet.Found -> FoundSheet(ui); is Sheet.Detail -> DetailSheet(ui, s.id); is Sheet.Log -> LogSheet(ui, s.id); is Sheet.Lists -> ListSheet(ui, s.link, s.choice); is Sheet.Item -> ItemSheet(ui, s.item) } } }
    }
    ui.ask?.let { a -> AlertDialog({ ui.ask = null }, containerColor = p.bg, title = { Text("現在用的是行動數據", fontSize = 20.sp) }, text = { Text("影片可能會用掉不少流量。") },
        confirmButton = { TextButton({ ui.ask = null; a.go(false) }) { Text("等 Wi-Fi 再吃") } }, dismissButton = { TextButton({ ui.ask = null; a.go(true) }) { Text("現在就吃") } }) }
}
@OptIn(ExperimentalLayoutApi::class) @Composable private fun WindowInsets.Companion.isImeVisibleCompat() = WindowInsets.isImeVisible

@Composable private fun NavBar(ui: Ui) {
    val p = LocalPal.current
    Row(Modifier.fillMaxWidth().background(p.card).navigationBarsPadding().padding(horizontal = 8.dp).padding(top = 6.dp, bottom = 8.dp)) {
        listOf(Tab.HOME to Icons.Down, Tab.SNIFF to Icons.Nose, Tab.LIB to Icons.Lib, Tab.SET to Icons.Gear).forEach { (t, i) -> val on = ui.tab == t
            Column(Modifier.weight(1f).clip(RoundedCornerShape(20.dp)).selectable(on, role = Role.Tab) { ui.tab = t }.padding(vertical = 4.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Box(Modifier.size(60.dp, 32.dp).clip(RoundedCornerShape(16.dp)).background(if (on) Orange else androidx.compose.ui.graphics.Color.Transparent), Alignment.Center) { Icon(i, null, tint = if (on) Cocoa else p.ink) }
                Text(t.label, fontSize = 13.sp, lineHeight = 17.sp, fontWeight = if (on) FontWeight.Bold else FontWeight.Medium) } } }
}

/** 從其他 App 分享進來：浮出一張小卡，按一下就開吃，不必打開主畫面。 */
class ShareActivity : ComponentActivity() {
    override fun onCreate(b: Bundle?) {
        super.onCreate(b); enableEdgeToEdge(); val k = (application as EditionHost).kitchen
        val shared = intent.getStringExtra(Intent.EXTRA_TEXT) ?: intent.dataString.orEmpty(); val look = k.edition.recognizer.look(shared)
        if (look.links.isEmpty()) { Toast.makeText(this, "分享的內容裡沒有連結", Toast.LENGTH_SHORT).show(); finish(); return }
        val link = look.known.firstOrNull() ?: look.links[0]; val known = link.site != null; val list = k.edition.recognizer.listKind(link.url) != ListKind.NONE
        val title = intent.getStringExtra(Intent.EXTRA_SUBJECT)?.takeIf { it.isNotBlank() } ?: shared.replace(link.url, "").trim().takeIf { it.length in 2..120 }
        fun main(key: String) { startActivity(Intent(this, MainActivity::class.java).putExtra(key, link.url).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)); finish() }
        setContent { val s by k.settings.collectAsState(); VidNomTheme(when (s.night) { Night.ON -> true; Night.OFF -> false; else -> isSystemInDarkTheme() }) {
            val p = LocalPal.current; val wait = k.metered && s.wifiOnly
            Box(Modifier.fillMaxSize().tap("關閉") { finish() }.navigationBarsPadding().padding(14.dp), Alignment.BottomCenter) {
                Column(Modifier.widthIn(max = 480.dp).fillMaxWidth().clip(RoundedCornerShape(26.dp)).background(p.bg).padding(start = 16.dp, end = 14.dp, top = 14.dp, bottom = 10.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                        Monster(if (known) Mood.FULL else Mood.ASK, 52.dp)
                        Column(Modifier.weight(1f)) { Text(title ?: if (known) "來自 ${link.site} 的影片" else "沒看過 ${link.host}", fontWeight = FontWeight.Bold, fontSize = 16.sp, maxLines = 2, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
                            Text(if (!known) "到網頁裡聞聞看有沒有影片" else if (wait) "${s.choice.label}，會等 Wi-Fi 再吃" else "用上次的設定：${s.choice.label}", color = p.sub, fontSize = 14.sp) }
                        PillButton(if (!known) "去嗅探" else "開吃", height = 48.dp) { if (!known) main(MainActivity.SNIFF) else if (list) main(MainActivity.FORMAT) else { k.add(link.url, s.choice, title); Toast.makeText(this@ShareActivity, if (wait) "排好了，連上 Wi-Fi 就開吃" else "開吃了", Toast.LENGTH_SHORT).show(); finish() } } }
                    if (known) LinkButton("改格式", Modifier.align(Alignment.End)) { main(MainActivity.FORMAT) } } } } }
    }
}
