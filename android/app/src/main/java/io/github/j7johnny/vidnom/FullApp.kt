package io.github.j7johnny.vidnom

import android.app.Application
import io.github.j7johnny.vidnom.core.engine.Edition
import io.github.j7johnny.vidnom.core.engine.EditionHost
import io.github.j7johnny.vidnom.core.link.Rules
import io.github.j7johnny.vidnom.core.queue.*
import io.github.j7johnny.vidnom.full.FfmpegPacker
import io.github.j7johnny.vidnom.full.YtDlp
import kotlinx.coroutines.*

/** GitHub 完整版：yt-dlp 引擎＋完整網站規則。 */
class FullApp : Application(), EditionHost {
    override val kitchen by lazy {
        fun asset(n: String) = assets.open(n).bufferedReader().use { it.readText() }
        val yt = YtDlp(this)
        Kitchen(this, Edition("GitHub 完整版", ABOUT, yt, FfmpegPacker(this, yt), Rules(asset("rules.json")), asset("known_sites.json")))
    }
    override fun onCreate() {
        super.onCreate(); kitchen.onBusy = { EatService.start(this) }
        MainScope().launch { kitchen.events.collect { Notes.event(this@FullApp, it) } }
    }
    private companion object { const val ABOUT = """GitHub 完整版，以 GPL-3.0 授權開放原始碼：
github.com/j7johnny/VidNom

使用的開放原始碼專案：
• yt-dlp（Unlicense）
• youtubedl-android（GPL-3.0）
• FFmpeg（GPL／LGPL）
• QuickJS（MIT）、Python（PSF）
• OkHttp、Jetpack Compose（Apache-2.0）
• 粉圓 Huninn 字型（SIL OFL 1.1）

VidNom 不會破解版權保護（DRM），也不會繞過網站的登入或驗證。請只下載你有權保存的內容。""" }
}
