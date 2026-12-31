package io.github.j7johnny.vidnom.core.ui

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import io.github.j7johnny.vidnom.core.*
import io.github.j7johnny.vidnom.core.queue.*

fun moodOf(j: Job) = when (j.state) { JobState.PARSE, JobState.EAT, JobState.PACK -> Mood.EATING; JobState.WAIT -> Mood.HUNGRY; JobState.PAUSE -> Mood.SLEEP; JobState.VERIFY -> Mood.ASK; JobState.FAIL -> Mood.SICK; JobState.DONE -> Mood.FULL }
private enum class Filter(val label: String, val ok: (Job) -> Boolean) { ALL("全部", { true }), BUSY("進行中", { it.state.active || it.state == JobState.WAIT || it.state == JobState.PAUSE }), HELP("要處理", { it.state.needsHelp }), DONE("完成", { it.state == JobState.DONE }) }

@Composable fun HomeScreen(ui: Ui) {
    val p = LocalPal.current; val jobs by ui.kitchen.jobs.collectAsState(); var filter by remember { mutableStateOf(Filter.ALL) }
    val act = jobs.filter { it.state.active }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 24.dp)) {
        item("head") { Row(Modifier.fillMaxWidth().padding(20.dp, 16.dp, 20.dp, 12.dp), Arrangement.SpaceBetween, Alignment.CenterVertically) { Heading("VidNom")
            Text(if (jobs.isEmpty()) "肚子空空" else if (act.isEmpty()) "目前沒有下載中" else "${act.size} 支正在下載", color = p.sub, fontSize = 14.sp) } }
        item("stage") { if (jobs.isEmpty()) Hungry() else Stage(jobs, act) }
        item("paste") { PasteBar(ui, jobs.isEmpty()) }
        if (jobs.isEmpty()) item("tips") { Row(Modifier.padding(16.dp, 14.dp).height(IntrinsicSize.Min), Arrangement.spacedBy(12.dp)) {
            Tip("用嗅探找影片", "逛網頁時自動聞出能下載的影片") { ui.sniff(null) }; Tip("一次貼很多個", "雜亂文字也行，我會挑出連結") { ui.paste(ui.clipText()) } } }
        else {
            item("filter") { Row(Modifier.horizontalScroll(rememberScrollState()).padding(16.dp, 8.dp, 16.dp, 6.dp), Arrangement.spacedBy(4.dp), Alignment.CenterVertically) {
                Filter.entries.forEach { f -> val on = f == filter; Box(Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(22.dp)).background(if (on) p.ink else Color.Transparent).tap { filter = f }.semantics { selected = on }, Alignment.Center) {
                    Text("${f.label} ${jobs.count(f.ok)}", Modifier.padding(horizontal = 14.dp), color = if (on) p.bg else p.ink, fontSize = 14.sp, fontWeight = FontWeight.Medium) } }
                if (filter == Filter.DONE && jobs.any(Filter.DONE.ok)) LinkButton("清空") { ui.kitchen.clearDone(); ui.say("已從清單清空，影片還在片庫") }
                if (filter == Filter.HELP && jobs.any { it.state == JobState.FAIL }) LinkButton("全部重試") { ui.kitchen.retryAll() } } }
            val shown = jobs.filter(filter.ok)
            if (shown.isEmpty()) item("none") { Text("這裡沒有項目", Modifier.fillMaxWidth().padding(32.dp), color = p.sub, textAlign = TextAlign.Center) }
            items(shown, { it.id }) { j -> JobRow(ui, j, Modifier.animateItem().padding(horizontal = 16.dp, vertical = 5.dp)) }
        }
    }
}

@Composable private fun Stage(jobs: List<Job>, act: List<Job>) {
    val pct = overall(jobs); val paused = jobs.any { it.state == JobState.PAUSE || it.state == JobState.WAIT }; val stuck = jobs.any { it.state.needsHelp }
    Box(Modifier.padding(horizontal = 16.dp).fillMaxWidth().height(196.dp).clip(RoundedCornerShape(28.dp)).background(Peach)) {
        val fat = 0.94f + pct * 0.0018f
        if (act.isNotEmpty() || paused) Reel(act.isNotEmpty(), Modifier.align(Alignment.TopStart).padding(start = 112.dp, top = 125.dp).fillMaxWidth().height(20.dp))
        Monster(if (act.isNotEmpty()) Mood.EATING else if (paused) Mood.SLEEP else if (stuck) Mood.ASK else Mood.FULL, 148.dp, Modifier.padding(start = 14.dp, top = 28.dp).graphicsLayer { transformOrigin = TransformOrigin(0f, 1f); scaleX = fat })
        if (act.isNotEmpty()) Reel(true, Modifier.align(Alignment.TopStart).padding(start = 112.dp, top = 125.dp).fillMaxWidth().height(20.dp))   // 膠捲從嘴裡進去，要蓋在臉上
        Column(Modifier.align(Alignment.TopEnd).padding(end = 20.dp, top = 14.dp), horizontalAlignment = Alignment.End) {
            Text("$pct%", color = Cocoa, fontFamily = Huninn, fontSize = 52.sp, lineHeight = 58.sp, style = TextStyle(fontFeatureSettings = "tnum"))
            Text(if (act.isNotEmpty()) "正在吃 ${act.size} 支影片" else if (paused) "休息中" else if (stuck) "有影片要你幫忙" else "全部吃完了", color = Cocoa, fontSize = 14.sp) }
        val sp = act.sumOf { it.speed }
        if (sp > 0) Text(listOf("%.1f MB/s".format(sp / 1e6), etaText(act)).filter { it.isNotEmpty() }.joinToString("，"), Modifier.align(Alignment.BottomEnd).padding(end = 20.dp, bottom = 12.dp), color = Cocoa, fontSize = 14.sp)
    }
}
@Composable private fun Hungry() = Column(Modifier.padding(horizontal = 16.dp).fillMaxWidth().clip(RoundedCornerShape(28.dp)).background(Peach).padding(24.dp, 28.dp), horizontalAlignment = Alignment.CenterHorizontally) {
    Monster(Mood.HUNGRY, 156.dp); Spacer(Modifier.height(16.dp)); Heading("好片不放過，一口全吞下", size = 24.sp, color = Cocoa); Text("貼上連結，或從其他 App 按「分享」給我。", color = Cocoa, textAlign = TextAlign.Center) }
@Composable private fun RowScope.Tip(t: String, d: String, go: () -> Unit) = Column(Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(22.dp)).background(LocalPal.current.card).tap(onClick = go).padding(16.dp)) { Text(t, fontWeight = FontWeight.Bold, fontSize = 16.sp); Text(d, fontSize = 14.sp) }

@Composable private fun PasteBar(ui: Ui, empty: Boolean) {
    val p = LocalPal.current; val s by ui.kitchen.settings.collectAsState(); val look = remember(ui.text) { ui.rec.look(ui.text) }; val any = look.links.isNotEmpty(); val known = look.known.isNotEmpty(); val focus = androidx.compose.ui.platform.LocalFocusManager.current
    Column(Modifier.padding(16.dp, 14.dp, 16.dp, 4.dp).clip(RoundedCornerShape(30.dp)).background(p.card).border(2.dp, p.ink, RoundedCornerShape(30.dp)).padding(2.dp)) {
        Row(Modifier.heightIn(min = 56.dp).padding(start = 18.dp, end = 6.dp), Arrangement.spacedBy(8.dp), Alignment.CenterVertically) {
            Field(ui.text, { ui.text = it }, if (empty) "貼上影片連結" else "貼上下一個連結", Modifier.weight(1f), ImeAction.Go) { if (any) ui.go() }
            if (ui.text.isNotEmpty() && !any) IconBtn(Icons.Close, "清除") { ui.text = "" }
            PillButton(if (!any) "貼上" else if (known) "開吃" else "去嗅探") { if (!any && ui.text.isNotEmpty()) ui.text = ""; focus.clearFocus(); ui.go() } }
        if (any) Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(bottomStart = 28.dp, bottomEnd = 28.dp)).background(p.peach).padding(14.dp, 8.dp, 8.dp, 10.dp).semantics { liveRegion = LiveRegionMode.Polite }, Arrangement.spacedBy(12.dp), Alignment.CenterVertically) {
            Monster(if (known) Mood.FULL else Mood.ASK, 40.dp)
            Column(Modifier.weight(1f)) { val n = look.links.size
                Text(if (n > 1) "找到 $n 個連結" else if (known) if (look.known[0].site == "影片檔案") "這是影片檔案，直接吃" else "認得 ${look.known[0].site}，直接吃" else "沒看過 ${look.unknown[0].host}", fontWeight = FontWeight.Bold)
                Text(if (n > 1) listOfNotNull("${look.known.size} 個直接下載".takeIf { known }, "${look.unknown.size} 個要去嗅探".takeIf { look.unknown.isNotEmpty() }).joinToString("，") else if (known) "用上次的設定：${s.choice.label}" else "到網頁裡聞聞看有沒有影片", fontSize = 14.sp) }
            if (known) LinkButton("改格式") { ui.sheet = Sheet.Add(look.known) } }
    }
}
@Composable fun Field(value: String, change: (String) -> Unit, hint: String, modifier: Modifier = Modifier, ime: ImeAction = ImeAction.Done, keyboard: KeyboardType = KeyboardType.Uri, done: () -> Unit = {}) { val p = LocalPal.current; val focus = androidx.compose.ui.platform.LocalFocusManager.current
    BasicTextField(value, change, modifier.semantics { contentDescription = hint }, textStyle = TextStyle(color = p.ink, fontSize = 16.sp), singleLine = true, cursorBrush = SolidColor(p.link), keyboardOptions = KeyboardOptions(keyboardType = keyboard, imeAction = ime), keyboardActions = KeyboardActions { focus.clearFocus(); done() },
        decorationBox = { f -> Box(Modifier.heightIn(min = 48.dp), Alignment.CenterStart) { if (value.isEmpty()) Text(hint, color = p.sub, fontSize = 16.sp, maxLines = 1); f() } }) }

fun metaOf(k: Kitchen, j: Job): String = when (j.state) {
    JobState.WAIT -> k.waitText(j); JobState.PARSE -> j.note.ifEmpty { "準備中" }; JobState.PACK -> "快好了，正在打包"
    JobState.EAT -> listOfNotNull(j.note.ifEmpty { null }, "${j.pct.toInt()}%", doneLabel(j).takeIf { j.height > 0 || j.choice.kind != Kind.VIDEO }, j.total.takeIf { it > 0 }?.let { "共 ${sizeText(it)}" }).joinToString("，")
    JobState.PAUSE -> j.note.ifEmpty { "已暫停在 ${j.pct.toInt()}%" }; JobState.VERIFY -> "需要你幫忙驗證"; JobState.FAIL -> j.note; JobState.DONE -> "${doneLabel(j)}，已存到片庫".let { if (j.choice.kind == Kind.SUBS) "字幕已存到下載資料夾" else if (j.note.isEmpty()) it else "$it。${j.note}" } }

@Composable private fun JobRow(ui: Ui, j: Job, modifier: Modifier) {
    val p = LocalPal.current; val k = ui.kitchen
    Column(modifier.fillMaxWidth().clip(RoundedCornerShape(22.dp)).background(p.card).padding(bottom = if (j.state == JobState.DONE) 0.dp else 12.dp)) {
        Row(Modifier.padding(end = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Row(Modifier.weight(1f).tap("看詳情") { ui.sheet = Sheet.Detail(j.id) }.padding(14.dp, 12.dp, 8.dp, 10.dp), Arrangement.spacedBy(12.dp), Alignment.CenterVertically) {
                Thumb(j.url, rememberPicture(j.thumb) ?: j.outputs.firstOrNull()?.takeIf { j.choice.kind == Kind.VIDEO }?.let { rememberVideo(it) }, Modifier.size(64.dp, 48.dp).clip(RoundedCornerShape(12.dp)))
                Column(Modifier.weight(1f)) { Text(j.name, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis); Text(metaOf(k, j), color = p.sub, fontSize = 14.sp, lineHeight = 20.sp, maxLines = if (j.state == JobState.FAIL) 2 else 1, overflow = TextOverflow.Ellipsis) } }
            when (j.state) {
                JobState.PARSE, JobState.EAT, JobState.PACK, JobState.WAIT -> IconBtn(Icons.Pause, "暫停 ${j.name}") { k.pause(j.id) }
                JobState.PAUSE -> IconBtn(Icons.Play, "繼續 ${j.name}") { k.resume(j.id) }
                JobState.VERIFY -> IconBtn(Icons.Shield, "去驗證") { ui.verify(j) }
                JobState.FAIL -> if (j.trySniff) IconBtn(Icons.Nose, "去嗅探") { ui.sniff(j.media?.page ?: j.url) } else IconBtn(Icons.Retry, "重試 ${j.name}") { k.resume(j.id) }
                JobState.DONE -> if (j.choice.kind == Kind.SUBS) IconBtn(Icons.Share, "分享") { j.outputs.firstOrNull()?.let { ui.share(it, "text/plain") } } else IconBtn(Icons.Play, "播放 ${j.name}") { k.library.value.firstOrNull { it.uri in j.outputs }?.let { ui.play(it.uri, it.mime) } ?: ui.say("檔案已經不在了") } } }
        if (j.state != JobState.DONE) Snake(j.pct, moodOf(j), 38.dp, Modifier.padding(horizontal = 14.dp), "${j.name} ${j.pct.toInt()}%")
    }
}
