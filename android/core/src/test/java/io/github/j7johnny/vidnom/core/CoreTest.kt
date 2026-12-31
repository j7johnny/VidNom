package io.github.j7johnny.vidnom.core

import io.github.j7johnny.vidnom.core.hls.*
import io.github.j7johnny.vidnom.core.store.SubNames
import io.github.j7johnny.vidnom.core.link.*
import io.github.j7johnny.vidnom.core.web.*
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

class CoreTest {
    private val rules = Rules("""{"_generic":{"label":"通用","strategy":"sniff","ad_hosts":["ads.test"],"player_frame_host":null,"play_selectors":["video"],"max_play_attempts":6},
        "demo":{"label":"Demo","hosts":["demo.test","www.demo.test"],"strategy":"token-session"},
        "two":{"label":"Two","hosts":["two.test"],"player_frame_host":"^video\\d*\\.two\\.test$","max_play_attempts":8}}""")
    private val rec = Recognizer(rules, """{"youtube.com":"YouTube","youtu.be":"YouTube","x.com":"X"}""", setOf("blocked.test"))

    @Test fun 連結辨識() {
        fun sites(t: String) = rec.look(t).links.map { it.host to it.site }
        assertEquals(listOf("youtu.be" to "YouTube"), sites("https://youtu.be/abc"))
        assertEquals(listOf("m.youtube.com" to "YouTube"), sites("看這支：https://m.youtube.com/watch?v=1，超好笑"))
        assertEquals(listOf("notyoutube.com" to null), sites("notyoutube.com/x"))
        assertEquals(listOf("zh.demo.test" to "Demo"), sites("https://zh.demo.test/1"))
        assertEquals(listOf("cdn.a.test" to "影片檔案"), sites("https://cdn.a.test/v.m3u8?x=1"))
        assertEquals(listOf("x.com" to "X", "foo.tv" to null), sites("(https://x.com/a/1) 和 https://foo.tv/2."))
        assertEquals(emptyList<Any>(), sites("今天天氣 v1.2.final 不錯 a@b.com"))
        assertEquals(listOf("blocked.test" to null), sites("https://blocked.test/a.mp4"))
        assertEquals(1, rec.look("https://x.com/1 https://x.com/1").links.size)
    }
    @Test fun 播放清單() {
        assertEquals(ListKind.MIXED, rec.listKind("https://www.youtube.com/watch?v=a&list=b"))
        assertEquals(ListKind.WHOLE, rec.listKind("https://www.youtube.com/playlist?list=b"))
        assertEquals(ListKind.WHOLE, rec.listKind("https://www.youtube.com/@someone"))
        assertEquals(ListKind.NONE, rec.listKind("https://www.youtube.com/watch?v=a"))
        assertEquals("https://www.youtube.com/watch?v=a&t=3", rec.withoutList("https://www.youtube.com/watch?v=a&list=b&index=2&t=3"))
    }
    @Test fun 規則繼承與廣告() {
        assertTrue(rules.of("www.demo.test")!!.tokenSession); assertFalse(rules.of("two.test")!!.tokenSession)
        assertEquals(listOf("video"), rules.of("two.test")!!.playSelectors); assertEquals(8, rules.of("two.test")!!.attempts)
        assertTrue(rules.of("two.test")!!.playerHost!!.containsMatchIn("video3.two.test")); assertNull(rules.of("demo.test")!!.playerHost)
        assertTrue(rules.isAd("a.ads.test")); assertFalse(rules.isAd("badads.test"))
    }
    @Test fun 檔名與標題() {
        assertEquals("好片 - 第一集", cleanTitle("(2) 好片 - 第一集 | Demo", rules.labels))
        assertEquals("a_b_c", safeName("a/b:c. "))
        assertTrue(safeName("影".repeat(200)).toByteArray().size <= 180)
        assertEquals("影片", safeName(" .. "))
    }
    @Test fun 主清單() {
        val m = Hls.master("""#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="中文",DEFAULT=YES,URI="a/zh.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="x",LANGUAGE="zh",URI="s.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=100,RESOLUTION=640x360,CODECS="avc1,mp4a",AUDIO="a",SUBTITLES="s"
360/i.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=900,RESOLUTION=1920x1080,AUDIO="a"
/1080/i.m3u8?k=1""", "https://h.test/v/master.m3u8")
        assertEquals("https://h.test/1080/i.m3u8?k=1", m.pick(null).url); assertEquals(360, m.pick(720).height); assertEquals(360, m.pick(144).height)
        assertEquals("https://h.test/v/a/zh.m3u8", m.audioFor(m.pick(null))!!.url); assertEquals("zh", m.subsFor(m.pick(360))[0].lang)
    }
    @Test fun 分段清單() {
        val p = Hls.media("""#EXTM3U
#EXT-X-MEDIA-SEQUENCE:5
#EXT-X-KEY:METHOD=AES-128,URI="k.bin"
#EXTINF:4.0,
a.ts
#EXT-X-DISCONTINUITY
#EXT-X-KEY:METHOD=AES-128,URI="k2.bin",IV=0x0000000000000000000000000000000A
#EXTINF:2.5,
#EXT-X-BYTERANGE:100@50
b.ts
#EXTINF:1,
#EXT-X-BYTERANGE:30
b.ts
#EXT-X-ENDLIST""", "https://h.test/v/i.m3u8")
        assertEquals(3, p.segments.size); assertFalse(p.live); assertFalse(p.drm); assertEquals(7.5, p.seconds, 0.001)
        assertEquals(5, Hls.ivOf(p.segments[0])[15].toInt()); assertEquals(10, Hls.ivOf(p.segments[1])[15].toInt())
        assertTrue(p.segments[1].gap); assertEquals(Range(150, 30), p.segments[2].range)
        assertTrue(Hls.media("#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://x\"\n#EXTINF:1,\na.ts", "https://h.test/").drm)
        assertTrue(Hls.media("#EXTM3U\n#EXTINF:1,\na.ts", "https://h.test/").live)
    }
    @Test fun 移除圖片前綴() {
        val ts = ByteArray(188 * 3) { if (it % 188 == 0) 0x47 else 1 }
        fun chunk(t: String, n: Int) = byteArrayOf(0, 0, 0, n.toByte()) + t.toByteArray() + ByteArray(n + 4)
        val png = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A) + chunk("IHDR", 13) + chunk("IDAT", 20) + chunk("IEND", 0)
        assertArrayEquals(ts, TsFix.strip(png + ts)); assertArrayEquals(ts, TsFix.strip(ts))
        assertThrows(IllegalArgumentException::class.java) { TsFix.strip(png + ByteArray(188)) }
        assertThrows(IllegalArgumentException::class.java) { TsFix.strip(png) }
    }

    @Test fun 字幕檔名跟著影片() {
        assertTrue(SubNames.belongs("片.mp4", "片.zh-TW.srt")); assertTrue(SubNames.belongs("片 (1).mp4", "片.zh (1).srt")); assertTrue(SubNames.belongs("片 (1).mp4", "片 (1).zh.srt"))
        assertFalse(SubNames.belongs("片.mp4", "片 2.zh.srt")); assertFalse(SubNames.belongs("片.mp4", "片.zh (1).srt")); assertFalse(SubNames.belongs("片 (2).mp4", "片.zh (1).srt"))
        assertEquals(listOf("片.mp4", "片.zh.srt", "片.en.srt"), SubNames.fresh("片.mp4", listOf("zh", "en"), setOf("別的.mp4")))
        assertEquals(listOf("片 (1).mp4", "片 (1).zh.srt"), SubNames.fresh("片.mp4", listOf("zh"), setOf("片.ZH.srt")))
        assertEquals(listOf("片.mp4", "片.zh.srt", "片.zh-2.srt"), SubNames.fresh("片.mp4", listOf("zh", "zh"), emptySet()))
    }

    @Test fun 補段與缺段的說明() {
        val l = Playlist(List(728) { Segment("u$it", 10.0, it.toLong(), null, null, null, false) }, false, false)
        assertEquals("", Repairs(emptyMap(), emptyList(), l).say())
        assertEquals("來源有 10 段拿不到，已用 720p 補上（共 1 分 40 秒）", Repairs((1..10).associateWith { 720 }, emptyList(), l).say())
        assertEquals("來源少了 30 秒，播到 0:20、1:06:40 畫面會停住", Repairs(emptyMap(), listOf(2, 400, 401), l).say())
    }

    @Test fun 佔位圖和網頁不算影片() {
        val ts = ByteArray(188 * 5).also { d -> for (i in d.indices step 188) d[i] = 0x47 }
        assertArrayEquals(ts, TsFix.clean(ts)); assertArrayEquals(ts, TsFix.clean("JFIF 假的檔頭".toByteArray() + ts))
        for (ok in listOf("\u0000\u0000\u0000\u0018styp", "ID3\u0004")) assertTrue(TsFix.looksGood(ok.toByteArray(Charsets.ISO_8859_1) + ByteArray(20)))
        val webp = "RIFF@\u0000\u0000\u0000WEBPVP8X".toByteArray(Charsets.ISO_8859_1) + ByteArray(56)
        assertTrue(assertThrows(DeadSource::class.java) { TsFix.clean(webp) }.what.startsWith("圖片"))
        assertTrue(assertThrows(DeadSource::class.java) { TsFix.clean("<html>gone</html>".toByteArray()) }.what.startsWith("網頁"))
        assertThrows(DeadSource::class.java) { TsFix.clean(ByteArray(5000)) }
    }
    @Test fun 字幕轉換() {
        val v = "WEBVTT\n\n1\n00:01.000 --> 00:02.500 align:start\n<c.x>你好</c>\n\n00:01.000 --> 00:02.500\n你好\n\n01:00:03.000 --> 01:00:04.000\nA &amp; B\n"
        assertEquals("1\n00:00:01,000 --> 00:00:02,500\n你好\n\n2\n01:00:03,000 --> 01:00:04,000\nA & B\n\n", Subs.toSrt(v))
        assertTrue(Subs.isThumbnailTrack("WEBVTT\n\n00:00.000 --> 00:01.000\nsprite.jpg#xywh=0,0,1,1")); assertFalse(Subs.isThumbnailTrack(v))
    }
    @Test fun 授權轉送() = runBlocking {
        val t = Tokens { 1000.0 }
        t.observe("https://c.test/20261007/abcdefgh/i.m3u8?token=A&expires=1100&token_path=/abcdefgh/")
        assertTrue("token=A" in t.rewrite("https://c.test/20261007/abcdefgh/1.ts"))
        t.renewed("""{"success":true,"data":{"token":"B","expires":1200,"tokenPath":"/abcdefgh/"}}""")
        assertTrue("token=B" in t.rewrite("https://c.test/20261007/abcdefgh/1.ts?x=1"))
        t.observe("https://c.test/20261007/abcdefgh/i.m3u8?token=OLD&expires=1100&token_path=/abcdefgh/")
        assertTrue("token=B" in t.rewrite("https://c.test/20261007/abcdefgh/1.ts"))
        assertEquals("https://other.test/1.ts", t.rewrite("https://other.test/1.ts"))
    }
    @Test fun 分類() {
        assertEquals(MediaType.HLS, Classify.media("https://a.test/x", "application/vnd.apple.mpegurl")); assertNull(Classify.media("https://a.test/seg-1.ts"))
        assertEquals(MediaType.FILE, Classify.media("https://a.test/v.mp4?x")); assertNull(Classify.media("https://a.test/frag_12.mp4")); assertNull(Classify.media("blob:https://a"))
        assertEquals("vtt", Classify.subtitle("https://a.test/zh.vtt?1")); assertTrue(Classify.isChallenge("Just a moment..."))
    }
    @Test fun 存檔往返() {
        val j = Job(7, "https://a.test", "標題", "Demo", Choice(Kind.AUDIO, null, "m4a", SubMode.NONE), JobState.FAIL, 12.5f, media = MediaRef("https://a.test/v", MediaType.HLS, "p", mapOf("Referer" to "r"), listOf(SubRef("u", "zh"))), outputs = listOf("x"), made = 5)
        assertEquals(j, Job.of(org.json.JSONObject(j.json().toString())))
        assertEquals(JobState.WAIT, Job.of(j.copy(state = JobState.EAT).json()).state)
        val s = Settings(night = Night.ON, parallel = 3, folder = "content://x"); assertEquals(s, Settings.of(org.json.JSONObject(s.json().toString())))
    }
}
