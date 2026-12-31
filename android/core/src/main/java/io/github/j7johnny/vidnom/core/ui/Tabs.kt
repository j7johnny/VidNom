package io.github.j7johnny.vidnom.core.ui

import android.graphics.Bitmap
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.util.Size
import android.view.ViewGroup
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import androidx.compose.ui.viewinterop.AndroidView
import io.github.j7johnny.vidnom.core.*
import kotlinx.coroutines.launch

@Composable fun SniffScreen(ui: Ui) {
    val p = LocalPal.current; val b = ui.browser; val found by b.nose.found.collectAsState(); val n = found.count { it.hidden == null }
    var typed by remember { mutableStateOf<String?>(null) }   // null：顯示目前網址
    LaunchedEffect(b.popup) { b.popup?.let { u -> b.popup = null; ui.say("擋下一個彈出視窗：${u.host()}", "打開") { b.go(u) } } }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.padding(4.dp, 10.dp, 8.dp, 8.dp), Arrangement.spacedBy(4.dp), Alignment.CenterVertically) {
            IconBtn(Icons.Back, "上一頁") { b.back() }
            Row(Modifier.weight(1f).heightIn(min = 48.dp).clip(RoundedCornerShape(24.dp)).background(p.card).border(2.dp, p.ink, RoundedCornerShape(24.dp)).padding(horizontal = 18.dp), verticalAlignment = Alignment.CenterVertically) { Field(typed ?: b.url.removePrefix("https://"), { typed = it }, "網址或搜尋", Modifier.weight(1f), ImeAction.Go) { typed?.let(b::go); typed = null } }
            IconBtn(if (b.progress < 100) Icons.Close else Icons.Retry, if (b.progress < 100) "停止載入" else "重新整理") { if (b.started) if (b.progress < 100) b.web.stopLoading() else b.web.reload() } }
        Box(Modifier.weight(1f).padding(start = 12.dp, end = 12.dp, bottom = 12.dp).clip(RoundedCornerShape(22.dp)).background(if (b.started) Color.White else p.card)) {
            if (!b.started) Column(Modifier.align(Alignment.Center).padding(28.dp), horizontalAlignment = Alignment.CenterHorizontally) { Monster(Mood.HUNGRY, 120.dp); Heading("去哪裡找影片？", Modifier.padding(top = 14.dp), 24.sp)
                Text("在上面輸入網址，照平常那樣逛、登入、按播放。聞到影片時，右下角會告訴你。", Modifier.padding(top = 4.dp), color = p.sub, textAlign = TextAlign.Center) }
            else key(b.web) { AndroidView({ b.web.also { w -> (w.parent as? ViewGroup)?.removeView(w); w.layoutParams = ViewGroup.LayoutParams(-1, -1) } }, Modifier.fillMaxSize()) }
            if (b.progress < 100) LinearProgressIndicator({ b.progress / 100f }, Modifier.fillMaxWidth().align(Alignment.TopCenter), color = Orange, trackColor = Color.Transparent)
            if (b.challenged) Text("這個網站想確認你是真人。完成後會自動接著吃。", Modifier.align(Alignment.TopCenter).padding(12.dp).clip(RoundedCornerShape(16.dp)).background(Peach).padding(14.dp, 8.dp), color = Cocoa)
            if (n > 0) Row(Modifier.align(Alignment.BottomEnd).padding(12.dp).shadow(8.dp, RoundedCornerShape(34.dp)).clip(RoundedCornerShape(34.dp)).background(Orange).tap { ui.sheet = Sheet.Found }.padding(6.dp).padding(end = 18.dp).semantics { liveRegion = LiveRegionMode.Polite }, Arrangement.spacedBy(12.dp), Alignment.CenterVertically) {
                Box(Modifier.size(56.dp).clip(RoundedCornerShape(28.dp)).background(Cream), Alignment.Center) { Monster(Mood.FULL, 42.dp) }; Text("聞到 $n 支影片", color = Cocoa, fontWeight = FontWeight.Bold, fontSize = 17.sp) }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable fun LibraryScreen(ui: Ui) {
    val p = LocalPal.current; val all by ui.kitchen.library.collectAsState(); val moving by ui.kitchen.transfer.collectAsState(); var q by remember { mutableStateOf("") }; val l = all.filter { q.isBlank() || it.title.contains(q.trim(), true) || it.source.contains(q.trim(), true) }
    var on by remember { mutableStateOf<Set<String>?>(null) }   // null：沒有在選取
    val picks = all.filter { it.uri in on.orEmpty() }; fun flip(u: String) { on = on.orEmpty().let { if (u in it) it - u else it + u } }
    androidx.activity.compose.BackHandler(on != null) { on = null }
    Column(Modifier.fillMaxSize()) {
        LazyVerticalGrid(GridCells.Adaptive(150.dp), Modifier.weight(1f), contentPadding = PaddingValues(16.dp, 0.dp, 16.dp, 24.dp), horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            item("head", { GridItemSpan(maxLineSpan) }) { Row(Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(4.dp, 16.dp, 0.dp, 0.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) { Heading(if (on == null) "片庫" else "已選 ${picks.size} 支"); val c = if (on == null) all else picks; if (c.isNotEmpty()) Text((if (on == null) "${all.size} 支，" else "") + "共 ${sizeText(c.sumOf { it.size })}", color = p.sub, fontSize = 14.sp) }
                if (on != null) LinkButton(if (l.all { it.uri in on.orEmpty() }) "全不選" else "全選") { on = if (l.all { it.uri in on.orEmpty() }) emptySet() else on.orEmpty() + l.map { it.uri } }
                if (all.isNotEmpty()) LinkButton(if (on == null) "選取" else "取消") { on = if (on == null) emptySet() else null } } }
            moving?.let { t -> item("moving", { GridItemSpan(maxLineSpan) }) { Column(Modifier.clip(RoundedCornerShape(22.dp)).background(p.peach).padding(16.dp, 10.dp, 8.dp, 12.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) { Column(Modifier.weight(1f)) { Text("${t.label}，${t.pct}%", fontWeight = FontWeight.Bold); Text(t.name, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis) }; LinkButton("停止") { ui.kitchen.cancelTransfer() } }
                LinearProgressIndicator({ t.pct / 100f }, Modifier.fillMaxWidth().padding(end = 8.dp), color = Orange, trackColor = p.bg) } } }
            if (all.isEmpty()) item("none", { GridItemSpan(maxLineSpan) }) { Column(Modifier.padding(top = 60.dp), horizontalAlignment = Alignment.CenterHorizontally) { Monster(Mood.HUNGRY, 130.dp); Heading("還沒有吃下任何影片", Modifier.padding(top = 14.dp), 22.sp); Text("下載完成的影片會出現在這裡。", color = p.sub) } }
            else item("find", { GridItemSpan(maxLineSpan) }) { Box(Modifier.clip(RoundedCornerShape(24.dp)).background(p.card).padding(horizontal = 20.dp)) { Field(q, { q = it }, "搜尋名稱或來源", Modifier.fillMaxWidth(), ImeAction.Search, KeyboardType.Text) } }
            items(l, { it.uri }) { v -> val yes = v.uri in on.orEmpty(); Column(Modifier.animateItem()) {
                Box(Modifier.fillMaxWidth().height(108.dp).clip(RoundedCornerShape(18.dp)).border(3.dp, if (yes) Orange else Color.Transparent, RoundedCornerShape(18.dp))
                    .combinedClickable(onClickLabel = if (on == null) "播放 ${v.title}" else "選取 ${v.title}", onLongClickLabel = "選取", onLongClick = { flip(v.uri) }) { if (on == null) ui.play(v.uri, v.mime) else flip(v.uri) }.semantics { if (on != null) selected = yes }) {
                    Thumb(v.page + v.title, rememberVideo(v.uri), Modifier.fillMaxSize())
                    if (on != null) Box(Modifier.padding(8.dp).clip(RoundedCornerShape(9.dp)).background(p.bg)) { Tick(yes) }
                    if (v.seconds > 0) Text(clock(v.seconds), Modifier.align(Alignment.BottomEnd).padding(8.dp).clip(RoundedCornerShape(8.dp)).background(Cocoa).padding(horizontal = 8.dp, vertical = 1.dp), color = Cream, fontSize = 13.sp) }
                Row(Modifier.padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) { Column(Modifier.weight(1f)) { Text(v.title, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis); Text("${v.label}，${sizeText(v.size)}", color = p.sub, fontSize = 14.sp, maxLines = 1) }
                    if (on == null) IconBtn(Icons.More, "更多：${v.title}", Modifier.offset(x = 8.dp)) { ui.sheet = Sheet.Item(v) } } } }
            if (all.isNotEmpty() && l.isEmpty()) item("miss", { GridItemSpan(maxLineSpan) }) { Text("找不到「$q」", Modifier.padding(32.dp), color = p.sub, textAlign = TextAlign.Center) }
        }
        if (on != null) Column(Modifier.fillMaxWidth().background(p.card).padding(16.dp, 10.dp)) {
            Text("字幕檔會跟著影片一起走", Modifier.padding(bottom = 8.dp), color = p.sub, fontSize = 14.sp)
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) { listOf("匯出" to false, "移動" to true).forEach { (t, m) -> BigButton(t, Modifier.weight(1f), picks.isNotEmpty(), 52.dp) { ui.carry(picks, m); on = null } } } }
    }
}
/** 影片檔的縮圖。 */
@Composable fun rememberVideo(uri: String): androidx.compose.ui.graphics.ImageBitmap? { val c = LocalContext.current; return rememberPicture(uri) { runCatching { c.contentResolver.loadThumbnail(Uri.parse(uri), Size(480, 320), null) }.getOrElse { frame(c, uri) } } }
private fun frame(c: android.content.Context, uri: String): Bitmap? = MediaMetadataRetriever().use { it.setDataSource(c, Uri.parse(uri)); it.getScaledFrameAtTime(3_000_000, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 480, 320) }

@Composable private fun Group(name: String, body: @Composable ColumnScope.() -> Unit) = Column(Modifier.padding(16.dp, 8.dp)) { Text(name, Modifier.padding(4.dp, 0.dp, 4.dp, 6.dp).semantics { heading() }, color = LocalPal.current.link, fontSize = 14.sp, fontWeight = FontWeight.Bold); Column(Modifier.clip(RoundedCornerShape(22.dp)).background(LocalPal.current.card).padding(16.dp, 4.dp), content = body) }
@Composable private fun Row2(k: String, hint: String = "", value: String = "", on: Boolean? = null, go: () -> Unit) { val p = LocalPal.current
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).tap(role = if (on != null) Role.Switch else Role.Button, onClick = go).semantics { if (on != null) toggleableState = androidx.compose.ui.state.ToggleableState(on) }.padding(vertical = 8.dp), Arrangement.spacedBy(12.dp), Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) { Text(k, fontSize = 16.sp); if (hint.isNotEmpty()) Text(hint, color = p.sub, fontSize = 14.sp, lineHeight = 19.sp) }
        if (value.isNotEmpty()) Text(value, Modifier.widthIn(max = 170.dp), color = p.sub, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        if (on != null) Box(Modifier.size(52.dp, 32.dp).clip(RoundedCornerShape(16.dp)).background(if (on) Color(0xFFC4660A) else Color(0xFF8D7768)).padding(4.dp), if (on) Alignment.CenterEnd else Alignment.CenterStart) { Box(Modifier.size(24.dp).clip(RoundedCornerShape(12.dp)).background(Color.White)) } } }

@Composable fun SettingsScreen(ui: Ui) {
    val k = ui.kitchen; val s by k.settings.collectAsState(); var d by remember { mutableStateOf("") }; val scope = rememberCoroutineScope(); val c = LocalContext.current; val engine = k.edition.engine
    var ver by remember { mutableStateOf("查詢中") }; var busy by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { ver = runCatching { engine?.version() }.getOrNull() ?: "無法啟動" }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 20.dp)) {
        Heading("設定", Modifier.padding(20.dp, 16.dp, 20.dp, 6.dp))
        Group("下載") { Row2("存到哪裡", value = s.folderName ?: "下載/VidNom") { d = "folder" }; Row2("預設畫質", value = heightText(s.choice.height)) { d = "quality" }; Row2("同時下載", value = "${s.parallel} 支") { d = "parallel" }; Row2("只用 Wi-Fi 下載", "用行動數據時會先問你", on = s.wifiOnly) { k.set { it.copy(wifiOnly = !it.wifiOnly) } } }
        Group("字幕") { Row2("保存方式", value = s.choice.subMode.label) { d = "sub" }; Row2("優先語言", value = langText(s.choice.langs)) { d = "lang" } }
        Group("方便一點") { Row2("自動帶入剪貼簿的連結", "只在打開 VidNom 時查看", on = s.clipboard) { k.set { it.copy(clipboard = !it.clipboard) } }; Row2("認得的網站貼上就開吃", "不用再按一次", on = s.autoEat) { k.set { it.copy(autoEat = !it.autoEat) } }; Row2("深色模式", value = s.night.label) { d = "night" } }
        Group("引擎與更新") { if (engine != null) Row2("下載引擎", if (busy) "正在更新…" else "網站常改版，每週會自動更新，也可以點這裡馬上更新", ver) { if (!busy) { busy = true; scope.launch { try { ver = engine.update(); ui.say("引擎已是最新：$ver") } catch (e: Trouble) { ui.say(e.message!!) } finally { busy = false } } } }; Row2("清除嗅探瀏覽器資料", "登入狀態、Cookie 和暫存都會清掉") { d = "wipe" } }
        Group("關於") { Row2("VidNom｜片片獸", "好片不放過，一口全吞下", c.packageManager.getPackageInfo(c.packageName, 0).versionName.orEmpty()) { d = "about" } }
    }
    val close = { d = "" }
    when (d) {
        "folder" -> PickDialog("存到哪裡", listOf(0 to "下載/VidNom", 1 to "選其他資料夾…"), if (s.folder == null) 0 else 1, close) { if (it == 0) k.set { x -> x.copy(folder = null, folderName = null) } else ui.pickFolder() }
        "quality" -> PickDialog("預設畫質", listOf(null, 2160, 1440, 1080, 720, 480, 360).map { it to heightText(it) }, s.choice.height, close) { h -> k.set { it.copy(choice = it.choice.copy(height = h)) } }
        "parallel" -> PickDialog("同時下載", (1..4).map { it to "$it 支" }, s.parallel, close) { n -> k.set { it.copy(parallel = n) } }
        "sub" -> PickDialog("保存方式", SubMode.entries.map { it to it.label }, s.choice.subMode, close) { m -> k.set { it.copy(choice = it.choice.copy(subMode = m)) } }
        "lang" -> LangDialog(s.choice.langs, close) { l -> k.set { it.copy(choice = it.choice.copy(langs = l)) } }
        "night" -> PickDialog("深色模式", Night.entries.map { it to it.label }, s.night, close) { n -> k.set { it.copy(night = n) } }
        "wipe" -> AlertDialog(close, containerColor = LocalPal.current.bg, title = { Text("要清除瀏覽器資料嗎？", fontSize = 20.sp) }, text = { Text("在嗅探裡登入過的網站都會登出。下載好的影片不受影響。") }, confirmButton = { TextButton({ close(); ui.browser.wipe { ui.say("清乾淨了") } }) { Text("清除") } }, dismissButton = { TextButton(close) { Text("取消") } })
        "about" -> AlertDialog(close, containerColor = LocalPal.current.bg, title = { Text("關於 VidNom", fontSize = 20.sp) }, confirmButton = { TextButton(close) { Text("好") } }, text = { Column(Modifier.verticalScroll(rememberScrollState())) { Text(k.edition.about) } })
    }
}
