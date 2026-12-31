package io.github.j7johnny.vidnom.core.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.engine.*
import io.github.j7johnny.vidnom.core.link.*
import io.github.j7johnny.vidnom.core.queue.*
import io.github.j7johnny.vidnom.core.web.Scent
import kotlinx.coroutines.CancellationException

val LANGS = listOf("zh" to "中文", "en" to "英文", "ja" to "日文", "ko" to "韓文")
fun langText(s: String) = s.split(',').joinToString("、") { c -> LANGS.firstOrNull { it.first == c }?.second ?: c }
fun heightText(h: Int?) = when (h) { null -> "最佳"; 2160 -> "4K"; else -> "${h}p" }

@Composable private fun Pick(title: String, hint: String, on: Boolean, modifier: Modifier, go: () -> Unit) { val p = LocalPal.current
    Column(modifier.heightIn(min = 64.dp).clip(RoundedCornerShape(18.dp)).background(if (on) Orange else p.card).border(2.dp, if (on) Cocoa else Color.Transparent, RoundedCornerShape(18.dp)).tap(onClick = go).semantics { selected = on }.padding(14.dp, 8.dp), Arrangement.Center) {
        Text(title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = if (on) Cocoa else p.ink); if (hint.isNotEmpty()) Text(hint, fontSize = 14.sp, lineHeight = 19.sp, color = if (on) Cocoa else p.ink) } }
@Composable fun ValueRow(k: String, v: String, line: Boolean = true, go: () -> Unit) { val p = LocalPal.current; if (line) HorizontalDivider(color = p.line)
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).tap(onClick = go), Arrangement.spacedBy(16.dp), Alignment.CenterVertically) { Text(k, fontSize = 16.sp); Text(v, Modifier.weight(1f), color = p.sub, textAlign = TextAlign.End, maxLines = 1, overflow = TextOverflow.Ellipsis) } }

@Composable fun NameDialog(now: String, close: () -> Unit, save: (String) -> Unit) { var t by remember { mutableStateOf(now) }; val p = LocalPal.current; val fr = remember { androidx.compose.ui.focus.FocusRequester() }
    LaunchedEffect(Unit) { kotlinx.coroutines.delay(150); runCatching { fr.requestFocus() } }
    AlertDialog(close, containerColor = p.bg, title = { Text("檔名", fontSize = 20.sp) }, text = { Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(18.dp)).background(p.card).padding(horizontal = 16.dp)) { Field(t, { t = it }, "用影片原本的標題", Modifier.fillMaxWidth().focusRequester(fr), keyboard = KeyboardType.Text) { save(t); close() } } },
        confirmButton = { TextButton({ save(t); close() }) { Text("好") } }, dismissButton = { TextButton(close) { Text("取消") } }) }
@Composable fun <T> PickDialog(title: String, options: List<Pair<T, String>>, now: T, close: () -> Unit, pick: (T) -> Unit) = AlertDialog(close, containerColor = LocalPal.current.bg, title = { Text(title, fontSize = 20.sp) }, confirmButton = { TextButton(close) { Text("取消") } },
    text = { Column(Modifier.verticalScroll(rememberScrollState())) { options.forEach { (v, l) -> Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).tap(role = Role.RadioButton) { pick(v); close() }, Arrangement.spacedBy(8.dp), Alignment.CenterVertically) { RadioButton(v == now, null); Text(l, fontSize = 16.sp) } } } })
@Composable fun LangDialog(now: String, close: () -> Unit, save: (String) -> Unit) { var on by remember { mutableStateOf(now.split(',').toSet()) }
    AlertDialog(close, containerColor = LocalPal.current.bg, title = { Text("優先語言", fontSize = 20.sp) }, text = { Column { LANGS.forEach { (c, l) -> Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).tap(role = Role.Checkbox) { on = if (c in on) on - c else on + c }, Arrangement.spacedBy(8.dp), Alignment.CenterVertically) { Checkbox(c in on, null); Text(l, fontSize = 16.sp) } } } },
        confirmButton = { TextButton({ if (on.isNotEmpty()) save(LANGS.map { it.first }.filter { it in on }.joinToString(",")); close() }) { Text("好") } }, dismissButton = { TextButton(close) { Text("取消") } }) }

/** 改格式。預設選項立刻可用，讀到實際畫質後再更新。 */
@Composable fun AddSheet(ui: Ui, links: List<Link>, job: Job? = null) {
    val p = LocalPal.current; val one = links.singleOrNull()?.takeIf { job != null || ui.rec.listKind(it.url) == ListKind.NONE }; val last = remember { job?.choice ?: ui.kitchen.settings.value.choice }
    var c by remember { mutableStateOf(last) }; var name by remember { mutableStateOf(job?.custom.orEmpty()) }; var dialog by remember { mutableIntStateOf(0) }
    var probe by remember { mutableStateOf<Probe?>(null) }; var trouble by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(one) { if (one != null) try { probe = if (job != null) ui.kitchen.probe(job) else ui.kitchen.probe(one.url) } catch (e: CancellationException) { throw e } catch (e: Exception) { trouble = (e as? Trouble)?.message ?: if (job != null) "暫時讀不到畫質，仍可直接重試" else "暫時讀不到影片資訊，仍可直接開吃" } }
    DisposableEffect(one) { onDispose { one?.let { ui.kitchen.unpeek(it.url) } } }
    val hs: List<Int?> = probe?.heights?.keys?.sortedDescending()?.takeIf { it.isNotEmpty() }?.let { l -> listOf<Int?>(null) + l.take(5) } ?: listOf(null, 1080, 720, 480)
    val shown = if (c.kind == Kind.VIDEO && c.height != null && c.height !in hs) hs.filterNotNull().firstOrNull { it <= c.height!! } ?: hs.last() else c.height
    fun size(h: Int?) = probe?.heights?.let { m -> if (h == null) m.maxByOrNull { it.key }?.value else m[h] } ?: 0L
    Column(Modifier.weight1Scroll()) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            Thumb(links[0].url, rememberPicture(probe?.thumb), Modifier.size(96.dp, 68.dp).clip(RoundedCornerShape(16.dp)))
            Column { Text(if (links.size > 1) "${links.size} 個連結" else if (one == null) "來自 ${links[0].site} 的播放清單" else job?.name ?: probe?.title?.ifEmpty { null } ?: "來自 ${one.site} 的影片", fontWeight = FontWeight.Bold, fontSize = 17.sp, lineHeight = 24.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(trouble ?: listOfNotNull(links.map { it.site }.distinct().joinToString("、"), if (one != null && probe == null) "正在看有哪些畫質" else probe?.seconds?.takeIf { it > 0 }?.let { clock(it) }).joinToString("，"), color = p.sub, fontSize = 14.sp) } }
        Row(Modifier.padding(top = 18.dp, bottom = 16.dp).clip(RoundedCornerShape(26.dp)).background(p.card).padding(4.dp)) { listOf(Kind.VIDEO to "影片", Kind.AUDIO to "音樂", Kind.SUBS to "只要字幕").forEach { (k, l) -> val on = c.kind == k
            Box(Modifier.weight(1f).heightIn(min = 44.dp).clip(RoundedCornerShape(22.dp)).background(if (on) p.ink else Color.Transparent).tap { c = c.copy(kind = k) }.semantics { selected = on }, Alignment.Center) { Text(l, color = if (on) p.bg else p.ink, fontWeight = FontWeight.Bold) } } }
        when (c.kind) {
            Kind.VIDEO -> if (probe?.heights?.isEmpty() == true) Text("這支影片只有一種畫質。", Modifier.padding(bottom = 14.dp)) else { Small("畫質"); hs.chunked(2).forEach { r -> Row(Modifier.padding(bottom = 8.dp), Arrangement.spacedBy(8.dp)) { r.forEach { h -> val s = size(h)
                Pick(heightText(h), if (h == null) (probe?.heights?.keys?.maxOrNull()?.let { "目前最高 ${heightText(it)}" } ?: "有多高吃多高") else if (s > 0) "約 ${sizeText(s)}" else when (h) { 1080 -> "一般手機看最剛好"; 720 -> "省一半空間"; 480 -> "最省流量"; else -> "" }, h == shown, Modifier.weight(1f)) { c = c.copy(height = h) } }; if (r.size == 1) Spacer(Modifier.weight(1f)) } } }
            Kind.AUDIO -> { Small("格式"); Row(Modifier.padding(bottom = 8.dp), Arrangement.spacedBy(8.dp)) { Pick("MP3", "到處都能播", c.audio == "mp3", Modifier.weight(1f)) { c = c.copy(audio = "mp3") }; Pick("M4A", "音質最好，較快", c.audio == "m4a", Modifier.weight(1f)) { c = c.copy(audio = "m4a") } } }
            Kind.SUBS -> { Small("語言"); Text(probe?.let { if (it.langs.isEmpty()) "這支影片沒有提供獨立字幕。" else "這支影片提供：" + it.langs.take(8).joinToString("、") } ?: "會下載你選的語言。", Modifier.padding(bottom = 8.dp)) } }
        if (one != null) ValueRow("檔名", name.ifEmpty { "用影片標題" }) { dialog = 1 }
        if (c.kind == Kind.VIDEO) ValueRow("字幕", c.subMode.label) { dialog = 2 }
        if (c.kind == Kind.SUBS || c.kind == Kind.VIDEO && c.subMode != SubMode.NONE) ValueRow("字幕語言", langText(c.langs)) { dialog = 3 }
    }
    val total = if (c.kind == Kind.VIDEO) size(shown) else if (c.kind == Kind.AUDIO) probe?.audioSize ?: 0 else 0
    BigButton(if (job != null) "用這個格式重試" + (if (total > 0) "（約 ${sizeText(total)}）" else "") else if (total > 0) "開吃（約 ${sizeText(total)}）" else if (links.size > 1) "開吃 ${links.size} 個" else if (one == null) "選要吃哪幾支" else "開吃", Modifier.padding(top = 12.dp)) {
        if (job != null) { ui.kitchen.redo(job.id, c, name); ui.sheet = null; return@BigButton }
        // 只有自己改過畫質才記下來，免得這支影片沒有 1080p 就把預設降低
        ui.kitchen.set { it.copy(choice = c) }; ui.text = ui.rec.look(ui.text).unknown.joinToString(" ") { it.url }; ui.eat(links, c, name.ifBlank { null }) }
    when (dialog) { 1 -> NameDialog(name.ifEmpty { probe?.title.orEmpty() }, { dialog = 0 }) { name = it.trim() }; 2 -> PickDialog("字幕", SubMode.entries.map { it to it.label }, c.subMode, { dialog = 0 }) { c = c.copy(subMode = it) }; 3 -> LangDialog(c.langs, { dialog = 0 }) { c = c.copy(langs = it) } }
}
@Composable private fun Small(t: String) = Text(t, Modifier.padding(bottom = 8.dp), color = LocalPal.current.sub, fontSize = 14.sp, fontWeight = FontWeight.Medium)
@Composable private fun Modifier.weight1Scroll() = heightIn(max = 560.dp).verticalScroll(rememberScrollState())

/** 播放清單：整張或只要這一支。 */
@Composable fun ListSheet(ui: Ui, link: Link, c: Choice) {
    val p = LocalPal.current; val mixed = ui.rec.listKind(link.url) == ListKind.MIXED; var list by remember { mutableStateOf<List<Entry>?>(null) }; var bad by remember { mutableStateOf<String?>(null) }; var off by remember { mutableStateOf(setOf<Int>()) }
    LaunchedEffect(link) { try { list = ui.kitchen.playlist(link.url).ifEmpty { throw Trouble("讀不到這張清單，可能是私人清單或已經刪除") } } catch (e: CancellationException) { throw e } catch (e: Exception) { bad = e.message } }
    Heading(if (mixed) "這支影片在播放清單裡" else "這是一整張清單", size = 24.sp)
    Text(bad ?: list?.let { "共 ${it.size} 支，${c.label}" } ?: "正在數有幾支…", Modifier.padding(bottom = 12.dp), color = p.sub, fontSize = 14.sp)
    list?.let { l -> LazyColumn(Modifier.heightIn(max = 360.dp).clip(RoundedCornerShape(20.dp)).background(p.card)) { itemsIndexed(l) { i, e -> val on = i !in off
        Row(Modifier.fillMaxWidth().tap(role = Role.Checkbox) { off = if (on) off + i else off - i }.semantics { toggleableState = androidx.compose.ui.state.ToggleableState(on) }.heightIn(min = 52.dp).padding(horizontal = 14.dp, vertical = 6.dp), Arrangement.spacedBy(12.dp), Alignment.CenterVertically) { Tick(on); Text(e.title, Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis); if (e.seconds > 0) Text(clock(e.seconds), color = p.sub, fontSize = 14.sp) } } }
        val n = l.size - off.size; BigButton(if (n > 0) "開吃 $n 支" else "先選要吃的影片", Modifier.padding(top = 14.dp), n > 0) { ui.eatList(l.filterIndexed { i, _ -> i !in off }, c) } }
    if (mixed) LinkButton("只要這一支", Modifier.fillMaxWidth().padding(top = 6.dp)) { ui.eat(listOf(link.copy(url = ui.rec.withoutList(link.url))), c) }
}
@Composable internal fun Tick(on: Boolean, off: Boolean = false) { val p = LocalPal.current; Box(Modifier.size(28.dp).clip(RoundedCornerShape(9.dp)).background(if (on) Orange else Color.Transparent).then(if (on) Modifier else Modifier.border(2.dp, if (off) p.line else p.sub, RoundedCornerShape(9.dp))), Alignment.Center) { if (on) Icon(Icons.Check, null, Modifier.size(18.dp), Cocoa) } }

fun scentTitles(l: List<Scent>, page: String, rules: Rules): List<Pair<String, Scent>> { val t = cleanTitle(page, rules.labels); return l.mapIndexed { i, s -> (if (l.size == 1 || i == 0) t else "$t (${i + 1})") to s } }

@Composable fun FoundSheet(ui: Ui) {
    val p = LocalPal.current; val all by ui.browser.nose.found.collectAsState(); var more by remember { mutableStateOf(false) }; val hidden = all.count { it.hidden != null }
    val l = scentTitles(all.filter { more || it.hidden == null }.sortedWith(compareBy<Scent> { it.drm || it.live }.thenByDescending { it.heights.firstOrNull() ?: 0 }.thenByDescending { it.seconds }), ui.browser.title, ui.kitchen.edition.rules)
    var on by remember { mutableStateOf(l.firstOrNull { !it.second.drm && !it.second.live }?.let { setOf(it.second.key) } ?: emptySet()) }; val s by ui.kitchen.settings.collectAsState()
    Heading("聞到 ${all.size - hidden} 支影片", size = 24.sp)
    if (hidden > 0) LinkButton(if (more) "收起廣告和片段" else "另外藏起 $hidden 個疑似廣告或片段，點這裡看") { more = !more } else Spacer(Modifier.height(12.dp))
    Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()), Arrangement.spacedBy(10.dp)) { l.forEach { (t, m) -> val no = m.drm || m.live; val yes = m.key in on && !no
        Row(Modifier.fillMaxWidth().heightIn(min = 76.dp).clip(RoundedCornerShape(20.dp)).background(if (no) Color.Transparent else p.card).border(2.dp, if (yes) Orange else Color.Transparent, RoundedCornerShape(20.dp)).clickable(!no, role = Role.Checkbox) { on = if (yes) on - m.key else on + m.key }.semantics { toggleableState = androidx.compose.ui.state.ToggleableState(yes) }.padding(14.dp, 10.dp), Arrangement.spacedBy(14.dp), Alignment.CenterVertically) {
            Tick(yes, no); Column(Modifier.weight(1f)) { Text(t, fontSize = 16.sp, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis); Text(m.meta + (m.hidden?.let { "（$it）" } ?: ""), color = p.sub, fontSize = 14.sp) } } } }
    val picks = l.filter { it.second.key in on }
    Text("用上次的設定：${s.choice.label}", Modifier.padding(top = 12.dp), color = p.sub, fontSize = 14.sp)
    BigButton(if (picks.isEmpty()) "先選要吃的影片" else "開吃 ${picks.size} 支", Modifier.padding(top = 8.dp), picks.isNotEmpty()) { ui.eatFound(picks) }
}

@Composable private fun RowScope.Act(icon: ImageVector, label: String, go: () -> Unit) = Column(Modifier.weight(1f).heightIn(min = 72.dp).clip(RoundedCornerShape(18.dp)).tap(onClick = go), Arrangement.spacedBy(6.dp, Alignment.CenterVertically), Alignment.CenterHorizontally) { Icon(icon, null, tint = LocalPal.current.ink); Text(label, fontSize = 14.sp, fontWeight = FontWeight.Medium) }
@Composable private fun Facts(l: List<Pair<String, String>>) { val p = LocalPal.current; Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(22.dp)).background(p.card).padding(16.dp, 6.dp)) { l.forEach { (k, v) -> Row(Modifier.padding(vertical = 8.dp), Arrangement.spacedBy(16.dp)) { Text(k, color = p.sub); Text(v, Modifier.weight(1f), textAlign = TextAlign.End) } } } }

@Composable fun DetailSheet(ui: Ui, id: Long) {
    val p = LocalPal.current; val jobs by ui.kitchen.jobs.collectAsState(); val j = jobs.firstOrNull { it.id == id }; val k = ui.kitchen; var name by remember { mutableStateOf(false) }
    if (j == null) { Text("這一項已經移除了", Modifier.padding(24.dp)); return }
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) { Monster(moodOf(j), 116.dp)
        Text(j.name, Modifier.padding(top = 10.dp), fontSize = 19.sp, lineHeight = 26.sp, fontWeight = FontWeight.Bold, textAlign = TextAlign.Center, maxLines = 3, overflow = TextOverflow.Ellipsis)
        Text(when (j.state) { JobState.EAT -> j.note.ifEmpty { "正在大口吃" }; JobState.PARSE -> j.note.ifEmpty { "正在準備" }; JobState.PACK -> "快好了，正在打包"; JobState.WAIT -> k.waitText(j); JobState.PAUSE -> j.note.ifEmpty { "先放下叉子，隨時可以繼續" }; JobState.DONE -> "吃完了，存在片庫裡" + if (j.note.isEmpty()) "" else "\n${j.note}"; else -> j.note }, Modifier.padding(top = 2.dp, bottom = 14.dp), color = p.sub, textAlign = TextAlign.Center) }
    Facts(listOfNotNull((if (j.state == JobState.DONE) "大小" else "進度") to (if (j.state == JobState.DONE) sizeText(j.total) else "${j.pct.toInt()}%" + if (j.total > 0) "（${sizeText(j.done)} / ${sizeText(j.total)}）" else ""), ("速度" to "%.1f MB/s".format(j.speed / 1e6)).takeIf { j.speed > 0 }, "來源" to j.source, "格式" to doneLabel(j), ("長度" to clock(j.seconds)).takeIf { j.seconds > 0 }, ("字幕" to "${j.choice.subMode.label}，${langText(j.choice.langs)}").takeIf { j.choice.kind == Kind.VIDEO && j.choice.subMode != SubMode.NONE }))
    val item = k.library.collectAsState().value.firstOrNull { it.uri in j.outputs }; val mod = Modifier.padding(top = 14.dp); fun close(f: () -> Unit): () -> Unit = { ui.sheet = null; f() }
    when (j.state) {
        JobState.PARSE, JobState.EAT, JobState.PACK -> BigButton("暫停", mod, onClick = close { k.pause(id) })
        JobState.WAIT -> if (k.metered) BigButton("用行動數據現在吃", mod, onClick = close { k.resume(id, true) }) else BigButton("不排隊，現在就吃", mod, onClick = close { k.rush(id) })
        JobState.PAUSE -> BigButton("繼續吃", mod, onClick = close { k.resume(id) }); JobState.VERIFY -> BigButton("開啟網頁完成驗證", mod) { ui.verify(j) }
        JobState.FAIL -> { if (j.trySniff) BigButton("到網頁裡聞聞看", mod) { ui.sniff(j.media?.page ?: j.url) }; if (j.trySniff) LinkButton("再試一次", Modifier.fillMaxWidth(), close { k.resume(id) }) else BigButton(if (j.short > 0) "再補一次" else if (j.pct > 1) "從停下的地方接著吃" else "再試一次", mod, onClick = close { k.resume(id) }) }
        JobState.DONE -> if (item != null) BigButton("播放", mod) { ui.play(item.uri, item.mime) } }
    if (j.state == JobState.FAIL && j.short > 0) LinkButton("缺幾段沒關係，先存檔", Modifier.fillMaxWidth().padding(top = 4.dp), close { k.settle(id) })
    if (j.state == JobState.FAIL || j.state == JobState.PAUSE || j.state == JobState.VERIFY) LinkButton("換格式再試", Modifier.fillMaxWidth().padding(top = 4.dp)) { ui.redo(j) }
    if (item != null) Row(Modifier.padding(top = 8.dp)) { Act(Icons.Out, "匯出") { ui.carry(listOf(item), false) }; Act(Icons.Folder, "移動") { ui.carry(listOf(item), true) } }
    Row(Modifier.padding(top = 8.dp)) { if (j.state == JobState.DONE) { if (item != null) Act(Icons.Share, "分享") { ui.share(item.uri, item.mime) } } else Act(Icons.Pen, "改名") { name = true }
        Act(Icons.Globe, "開網頁") { ui.sniff(j.media?.page ?: j.url) }; Act(Icons.Log, "紀錄") { ui.sheet = Sheet.Log(id) }; Act(Icons.Bin, "移除", close { k.remove(id); ui.say(if (j.state == JobState.DONE) "已移出清單，影片還在片庫" else "已移除") }) }
    if (name) NameDialog(j.name, { name = false }) { k.rename(id, it) }
}
@Composable fun LogSheet(ui: Ui, id: Long) { val p = LocalPal.current; val t = remember(id) { ui.kitchen.log(id).ifEmpty { "還沒有紀錄" } }
    Heading("紀錄", size = 24.sp); Box(Modifier.padding(vertical = 12.dp).fillMaxWidth().heightIn(max = 460.dp).clip(RoundedCornerShape(18.dp)).background(p.card)) { SelectionContainer { Text(t, Modifier.verticalScroll(rememberScrollState()).padding(14.dp), fontFamily = FontFamily.Monospace, fontSize = 12.sp, lineHeight = 17.sp) } }
    val c = androidx.compose.ui.platform.LocalContext.current; BigButton("複製") { c.getSystemService(android.content.ClipboardManager::class.java).setPrimaryClip(android.content.ClipData.newPlainText("VidNom", t)); ui.sheet = null; ui.say("紀錄已複製") } }

@Composable fun ItemSheet(ui: Ui, v: LibItem) { var del by remember { mutableStateOf(false) }; val subs by produceState(0, v) { value = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { ui.kitchen.subsOf(v).size } }
    Text(v.title, fontSize = 19.sp, lineHeight = 26.sp, fontWeight = FontWeight.Bold, maxLines = 3, overflow = TextOverflow.Ellipsis); Spacer(Modifier.height(12.dp))
    Facts(listOfNotNull("格式" to v.label, "大小" to sizeText(v.size), "長度" to clock(v.seconds), ("字幕" to "$subs 個檔案").takeIf { subs > 0 }, "來源" to v.source, "吃下的日子" to java.text.DateFormat.getDateInstance().format(v.added)))
    BigButton("播放", Modifier.padding(top = 14.dp)) { ui.play(v.uri, v.mime) }
    Row(Modifier.padding(top = 8.dp)) { Act(Icons.Share, "分享") { ui.share(v.uri, v.mime) }; Act(Icons.Out, "匯出") { ui.carry(listOf(v), false) }; Act(Icons.Folder, "移動") { ui.carry(listOf(v), true) }; Act(Icons.Globe, "開網頁") { ui.sniff(v.page) }; Act(Icons.Bin, "刪除") { del = true } }
    if (del) AlertDialog({ del = false }, containerColor = LocalPal.current.bg, title = { Text("要刪除這支影片嗎？", fontSize = 20.sp) }, text = { Text((if (subs > 0) "影片和 $subs 個字幕檔" else "檔案") + "會從手機刪除，無法復原。") },
        confirmButton = { TextButton({ ui.kitchen.forget(v, true); ui.sheet = null; ui.say("已刪除") }) { Text("刪除檔案") } }, dismissButton = { TextButton({ del = false }) { Text("取消") } }) }
