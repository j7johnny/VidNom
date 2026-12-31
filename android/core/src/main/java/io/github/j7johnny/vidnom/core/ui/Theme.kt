package io.github.j7johnny.vidnom.core.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.animation.core.*
import androidx.compose.foundation.*
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.addPathNodes
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.*
import io.github.j7johnny.vidnom.core.R
import io.github.j7johnny.vidnom.core.web.Http
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** 配色與 DESIGN.md 一致。橘底一律放深可可字。 */
data class Pal(val bg: Color, val card: Color, val ink: Color, val sub: Color, val peach: Color, val line: Color, val link: Color, val film: Color, val dark: Boolean)
val Day = Pal(Color(0xFFFFF6E6), Color.White, Color(0xFF402D24), Color(0xFF76584A), Color(0xFFFFE3BF), Color(0xFFE8D3B8), Color(0xFF8F4700), Color(0xFF402D24), false)
val Dusk = Pal(Color(0xFF241812), Color(0xFF36261D), Color(0xFFFFF1DC), Color(0xFFD2B79F), Color(0xFF5A3A20), Color(0xFF5C4536), Color(0xFFFFB866), Color(0xFFF0DCC4), true)
val Orange = Color(0xFFF49B38); val Cocoa = Color(0xFF402D24); val Peach = Color(0xFFFFD8A3); val Cream = Color(0xFFFFF6E6)
val LocalPal = staticCompositionLocalOf { Day }
val Huninn = FontFamily(Font(R.font.huninn))

@Composable fun VidNomTheme(dark: Boolean, content: @Composable () -> Unit) {
    val p = if (dark) Dusk else Day
    val scheme = (if (dark) darkColorScheme() else lightColorScheme()).copy(primary = p.link, onPrimary = p.bg, background = p.bg, onBackground = p.ink, surface = p.bg, onSurface = p.ink,
        surfaceContainerHigh = p.bg, surfaceContainerLow = p.bg, onSurfaceVariant = p.sub, outline = p.sub, inverseSurface = p.ink, inverseOnSurface = p.bg, inversePrimary = if (dark) Color(0xFF8F4700) else Color(0xFFFFB866))
    MaterialTheme(scheme) { CompositionLocalProvider(LocalPal provides p, LocalContentColor provides p.ink, LocalTextStyle provides TextStyle(fontSize = 15.sp, lineHeight = 22.sp, color = p.ink), content = content) }
}

object Icons {
    private fun of(d: String) = ImageVector.Builder(defaultWidth = 24.dp, defaultHeight = 24.dp, viewportWidth = 24f, viewportHeight = 24f)
        .addPath(addPathNodes(d), stroke = SolidColor(Color.Black), strokeLineWidth = 2.2f, strokeLineCap = StrokeCap.Round, strokeLineJoin = StrokeJoin.Round).build()
    val Pause = of("M9 5 V19 M15 5 V19"); val Play = of("M8 5 L19 12 L8 19 Z"); val Retry = of("M20 11 A8 8 0 1 0 18 17 M20 5 V11 H14")
    val Shield = of("M12 3 L20 6 V12 C20 17 16 20 12 21 C8 20 4 17 4 12 V6 Z M12 8 V13 M12 16.5 V16.6"); val Down = of("M12 4 V15 M7 10.5 L12 15.5 L17 10.5 M5 20 H19")
    val Nose = of("M10.5 4 A6.5 6.5 0 1 0 10.5 17 A6.5 6.5 0 1 0 10.5 4 M15.5 15.5 L21 21"); val Lib = of("M4 5 H20 V19 H4 Z M10 9 L15 12 L10 15 Z")
    val Gear = of("M4 7 H13 M19 7 H20 M16 4.5 V9.5 M4 17 H6 M12 17 H20 M9 14.5 V19.5"); val Pen = of("M5 19 L6 15 L16 5 L19 8 L9 18 Z")
    val Globe = of("M12 3 A9 9 0 1 0 12 21 A9 9 0 1 0 12 3 M3 12 H21 M12 3 C8 8 8 16 12 21 C16 16 16 8 12 3"); val Log = of("M6 4 H18 V20 H6 Z M9 9 H15 M9 13 H15")
    val Out = of("M12 4 V14 M8 10 L12 14 L16 10 M5 15 V20 H19 V15"); val Folder = of("M4 7 V19 H20 V9 H12 L10 6 H4 Z M9 14 H15 M13 12 L15 14 L13 16")
    val Bin = of("M5 7 H19 M9 7 V4 H15 V7 M7 7 L8 20 H16 L17 7"); val Share = of("M12 15 V4 M8 8 L12 4 L16 8 M5 13 V20 H19 V13"); val Back = of("M15 5 L8 12 L15 19")
    val Check = of("M5 12.5 L10 17.5 L19 7"); val More = of("M12 5.5 V5.6 M12 12 V12.1 M12 18.5 V18.6"); val Close = of("M6 6 L18 18 M18 6 L6 18")
}

// ---------------------------------------------------------------- 角色與進度條
@Composable private fun rememberChew(on: Boolean): State<Float> = if (!on) remember { mutableFloatStateOf(0f) } else
    rememberInfiniteTransition(label = "chew").animateFloat(0f, 1f, infiniteRepeatable(tween(260, easing = FastOutSlowInEasing), RepeatMode.Reverse), label = "chew")

@Composable fun Monster(mood: Mood, size: Dp, modifier: Modifier = Modifier) {
    val chew = rememberChew(mood == Mood.EATING)
    Canvas(modifier.size(size)) { drawIntoCanvas { Art.monster(it.nativeCanvas, this.size.width, mood, chew.value) } }
}

@Composable fun Snake(pct: Float, mood: Mood, height: Dp, modifier: Modifier = Modifier, label: String = "") {
    val p = LocalPal.current; val shown by animateFloatAsState(pct, tween(500), label = "pct"); val eat = mood == Mood.EATING; val chew = rememberChew(eat)
    val gulp = if (!eat) null else rememberInfiniteTransition(label = "gulp").animateFloat(0f, 1f, infiniteRepeatable(tween(2000, easing = LinearEasing)), label = "gulp")
    Canvas(modifier.fillMaxWidth().height(height).semantics { contentDescription = label; progressBarRangeInfo = ProgressBarRangeInfo(pct, 0f..100f) }) {
        drawIntoCanvas { Art.snake(it.nativeCanvas, size.width, size.height, shown, mood, p.film.toArgb(), p.card.toArgb(), chew.value, gulp?.value ?: -1f, density) }
    }
}

/** 主舞台上被吸進嘴裡的膠捲。 */
@Composable fun Reel(moving: Boolean, modifier: Modifier) {
    val at = if (!moving) null else rememberInfiniteTransition(label = "reel").animateFloat(0f, 56f, infiniteRepeatable(tween(1400, easing = LinearEasing)), label = "reel")
    Canvas(modifier.clipToBoundsCompat()) {
        drawRect(Cocoa); val s = -(at?.value ?: 0f) * density
        var x = s; while (x < size.width) { drawRect(Color(0xFFA8703F), androidx.compose.ui.geometry.Offset(x, 5 * density), androidx.compose.ui.geometry.Size(50 * density, size.height - 10 * density)); x += 56 * density }
        x = s; while (x < size.width) { for (y in listOf(2 * density, size.height - 4 * density)) drawRect(Cream, androidx.compose.ui.geometry.Offset(x, y), androidx.compose.ui.geometry.Size(5 * density, 2 * density)); x += 14 * density }
    }
}
private fun Modifier.clipToBoundsCompat() = clip(RectangleShape)

// ---------------------------------------------------------------- 小元件
@Composable fun Modifier.tap(label: String? = null, role: Role = Role.Button, onClick: () -> Unit) = clickable(onClickLabel = label, role = role, onClick = onClick)

@Composable fun BigButton(text: String, modifier: Modifier = Modifier, enabled: Boolean = true, height: Dp = 60.dp, onClick: () -> Unit) =
    Box(modifier.fillMaxWidth().heightIn(min = height).clip(RoundedCornerShape(30.dp)).background(if (enabled) Orange else LocalPal.current.line).clickable(enabled, role = Role.Button, onClick = onClick), Alignment.Center) {
        Text(text, Modifier.padding(horizontal = 20.dp, vertical = 10.dp), color = if (enabled) Cocoa else LocalPal.current.sub, fontWeight = FontWeight.Bold, fontSize = 18.sp) }

@Composable fun PillButton(text: String, modifier: Modifier = Modifier, height: Dp = 44.dp, onClick: () -> Unit) =
    Box(modifier.heightIn(min = height).clip(RoundedCornerShape(24.dp)).background(Orange).tap(onClick = onClick), Alignment.Center) { Text(text, Modifier.padding(horizontal = 20.dp), color = Cocoa, fontWeight = FontWeight.Bold, fontSize = 16.sp, maxLines = 1) }

@Composable fun LinkButton(text: String, modifier: Modifier = Modifier, onClick: () -> Unit) =
    Box(modifier.heightIn(min = 48.dp).clip(RoundedCornerShape(22.dp)).tap(onClick = onClick), Alignment.Center) { Text(text, Modifier.padding(horizontal = 12.dp), color = LocalPal.current.link, fontWeight = FontWeight.Bold) }

@Composable fun IconBtn(icon: ImageVector, label: String, modifier: Modifier = Modifier, tint: Color = LocalPal.current.ink, onClick: () -> Unit) =
    Box(modifier.size(48.dp).clip(RoundedCornerShape(24.dp)).tap(onClick = onClick).semantics { contentDescription = label }, Alignment.Center) { Icon(icon, null, tint = tint) }

@Composable fun Heading(text: String, modifier: Modifier = Modifier, size: TextUnit = 28.sp, color: Color = LocalPal.current.ink) =
    Text(text, modifier.semantics { heading() }, fontFamily = Huninn, fontSize = size, lineHeight = size * 1.3f, color = color)

private val pictures = LruCache<String, Bitmap>(60)
/** 縮圖：網址或自訂的讀取方式；讀不到就回傳 null，由呼叫端畫底圖。 */
@Composable fun rememberPicture(key: String?, load: (suspend () -> Bitmap?)? = null): ImageBitmap? {
    val b by produceState(key?.let(pictures::get), key) {
        if (key != null && value == null) value = withContext(Dispatchers.IO) { runCatching { load?.invoke() ?: if (key.startsWith("http")) Http.bytes(key, emptyMap()).let { d ->
            val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }; BitmapFactory.decodeByteArray(d, 0, d.size, o)
            BitmapFactory.decodeByteArray(d, 0, d.size, BitmapFactory.Options().apply { inSampleSize = maxOf(1, o.outWidth / 480) }) } else null }.getOrNull() }?.also { pictures.put(key, it) }
    }
    return b?.asImageBitmap()
}
private val TINTS = listOf(0xFF33506B to 0xFFE8B44C, 0xFF4F7A54 to 0xFFD9573B, 0xFF6B5B8C to 0xFFF0E2C4, 0xFF8C4A3A to 0xFFF2D8A7, 0xFF2F6F7E to 0xFFF3C98B, 0xFF7A5230 to 0xFFE3C08E)
@Composable fun Thumb(seed: String, image: ImageBitmap?, modifier: Modifier) {
    val (a, b) = TINTS[(seed.hashCode() and 0x7fffffff) % TINTS.size]
    if (image != null) Image(image, null, modifier, contentScale = androidx.compose.ui.layout.ContentScale.Crop)
    else Canvas(modifier.background(Color(a))) { drawCircle(Color(b), size.height * .42f, androidx.compose.ui.geometry.Offset(size.width * .42f, size.height * .98f)); drawCircle(Cream, size.height * .12f, androidx.compose.ui.geometry.Offset(size.width * .8f, size.height * .28f)) }
}
