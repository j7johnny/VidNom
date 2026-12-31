package io.github.j7johnny.vidnom.core.ui

import android.graphics.*
import androidx.core.graphics.PathParser
import androidx.core.graphics.withClip
import androidx.core.graphics.withTranslation

enum class Mood { HUNGRY, EATING, FULL, ASK, SICK, SLEEP }

/** 片片獸與貪吃進度條。用 android.graphics 畫，App 畫面和通知共用同一份。 */
object Art {
    const val ORANGE = 0xFFF49B38.toInt(); const val COCOA = 0xFF402D24.toInt(); private const val SHADE = 0xFFDD7F1C.toInt()
    private fun p(d: String) = PathParser.createPathFromPathData(d)
    private val BODY by lazy { p("M58 30 C50 24 40 20 33 21 C35 9 46 5 55 12 C60 16 61 22 61 26 C64 14 74 5 88 9 C89 20 82 28 70 31 C95 28 112 44 112 70 C112 97 95 112 60 112 C25 112 8 97 8 70 C8 44 26 28 58 30 Z") }
    private val PLAY by lazy { p("M54 79 L70 87 L54 95 Z") }
    private val SMILE by lazy { p("M32 76 L88 76 Q86 101 60 101 Q34 101 32 76 Z") }
    private val HAPPY by lazy { p("M31 60 Q40 47 49 60 M71 60 Q80 47 89 60") }
    private val SLEEP by lazy { p("M31 57 Q40 65 49 57 M71 57 Q80 65 89 57") }
    private val DIZZY by lazy { p("M33 50 L47 64 M47 50 L33 64 M73 50 L87 64 M87 50 L73 64") }
    private val BROW by lazy { p("M70 34 Q80 29 90 35") }
    private val WAVY by lazy { p("M34 88 Q42 78 50 88 T66 88 T84 88") }

    private fun fill(c: Int) = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = c }
    private fun line(w: Float) = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = COCOA; style = Paint.Style.STROKE; strokeWidth = w; strokeCap = Paint.Cap.ROUND }

    /** chew：0 張嘴、1 閉到最小。shadow：只畫剪影，用在頭與身體的分界。 */
    fun monster(c: Canvas, size: Float, mood: Mood, chew: Float = 0f, body: Int = ORANGE, shadow: Boolean = false) {
        c.save(); c.scale(size / 120f, size / 120f)
        if (!shadow) c.translate(0f, -2.5f * chew)
        c.drawPath(BODY, fill(if (shadow) SHADE else body))
        if (!shadow) {
            val ink = fill(COCOA)
            when (mood) {
                Mood.HUNGRY, Mood.EATING -> { c.drawOval(32.5f, 47f, 47.5f, 67f, ink); c.drawOval(72.5f, 47f, 87.5f, 67f, ink) }
                Mood.FULL -> c.drawPath(HAPPY, line(6f)); Mood.SLEEP -> c.drawPath(SLEEP, line(5f)); Mood.SICK -> c.drawPath(DIZZY, line(5.5f))
                Mood.ASK -> { c.drawOval(32.5f, 47f, 47.5f, 67f, ink); c.drawOval(70.5f, 41.5f, 89.5f, 66.5f, ink); c.drawPath(BROW, line(5f)) }
            }
            when (mood) {
                Mood.HUNGRY, Mood.EATING -> { c.save(); c.scale(1f, 1f - .58f * chew, 60f, 87f); c.drawRoundRect(26f, 74f, 94f, 100f, 13f, 13f, ink); c.drawPath(PLAY, fill(Color.WHITE)); c.restore() }
                Mood.FULL -> c.drawPath(SMILE, ink); Mood.SLEEP, Mood.ASK -> c.drawRoundRect(48f, 80f, 72f, 92f, 6f, 6f, ink); Mood.SICK -> c.drawPath(WAVY, line(6f))
            }
        }
        c.restore()
    }

    /** 片片獸沿著膠捲吃過去，身體長度就是進度。gulp：吞嚥的鼓起從頭（0）滑到尾（1），負數為不顯示。 */
    fun snake(c: Canvas, w: Float, h: Float, pct: Float, mood: Mood, film: Int, perf: Int, chew: Float = 0f, gulp: Float = -1f, dp: Float = 1f) {
        val head = (w - h) * pct.coerceIn(0f, 100f) / 100f; val bh = h * .68f; val bottom = h * .94f; val top = bottom - bh; val mid = (top + bottom) / 2; val end = head + h / 2
        if (pct <= 98f) {
            val fh = h * .28f; val ft = h * .725f - fh / 2; val fl = head + h * .6f
            c.drawRoundRect(fl, ft, w, ft + fh, 3 * dp, 3 * dp, fill(film)); val hole = fill(perf)
            var x = fl + 2 * dp; while (x + 3 * dp < w) { c.drawRect(x, ft + dp, x + 3 * dp, ft + 3 * dp, hole); c.drawRect(x, ft + fh - 3 * dp, x + 3 * dp, ft + fh - dp, hole); x += 7 * dp }
        }
        val o = fill(ORANGE); val step = h * .5f
        c.withClip(0f, top - bh * .12f, end, bottom + bh * .12f) {
            var x = 0f; while (x < end) { drawCircle(x + if (x == 0f) bh / 2 else step / 2, mid, bh / 2, o); x += step }
            drawRect(bh / 2, top + bh * .16f, end, bottom - bh * .16f, o)
            val crease = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = SHADE; strokeWidth = 1.5f * dp; strokeCap = Paint.Cap.ROUND }
            x = step; while (x < end) { drawLine(x, mid - bh * .23f, x, mid + bh * .23f, crease); x += step }
        }
        if (gulp in 0f..1f && pct > 20f) { val gx = end * (1 - gulp); val gh = bh * .61f; val gw = h * .4f; if (gx > gw) c.drawOval(gx - gw, mid - gh, gx + gw, mid + gh, o) }
        c.withTranslation(head - 1.5f * dp, 0f) { monster(this, h, mood, shadow = true) }
        c.withTranslation(head, 0f) { monster(this, h, mood, chew) }
    }

    fun monsterBitmap(px: Int, mood: Mood): Bitmap = Bitmap.createBitmap(px, px, Bitmap.Config.ARGB_8888).also { monster(Canvas(it), px.toFloat(), mood) }
    fun snakeBitmap(w: Int, h: Int, pct: Float, mood: Mood, dark: Boolean, dp: Float): Bitmap = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888).also {
        snake(Canvas(it), w.toFloat(), h.toFloat(), pct, mood, if (dark) 0xFFF0DCC4.toInt() else COCOA, if (dark) 0xFF36261D.toInt() else Color.WHITE, chew = .4f, dp = dp) }
}
