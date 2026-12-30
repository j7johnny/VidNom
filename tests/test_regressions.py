"""回歸測試（標準函式庫 unittest；不連外網、不讀寫使用者的設定）。

  用已安裝版本附帶的執行環境：
  "%LOCALAPPDATA%\\Programs\\UniVDL\\python\\python.exe" -B tests\\test_regressions.py
"""
import hashlib
import http.server
import io
import json
import os
import shutil
import ssl
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import wave
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_lib = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "UniVDL" / "lib"
_TMP = tempfile.mkdtemp(prefix="univdl-test-")
os.environ["LOCALAPPDATA"] = _TMP   # 必須在匯入 ytbatch 之前：core 會依此決定資料夾
sys.path.insert(0, str(ROOT))
if _lib.is_dir():
    sys.path.append(str(_lib))

from ytbatch import core, engine, gui, site_engine, sites  # noqa: E402
from ytbatch.sites import browser, live, webview2  # noqa: E402


# 測試會清空工具資料夾：若 core 先前已被匯入而指向使用者的真實資料夾，立即中止
if not core.DATA_DIR.resolve().is_relative_to(Path(_TMP).resolve()):
    raise SystemExit(f"測試環境未隔離：{core.DATA_DIR}")


def tearDownModule():
    shutil.rmtree(_TMP, ignore_errors=True)


def quiet(*_a, **_k):
    pass


class Server:
    """本機 HTTP 伺服器；routes: 路徑 -> (狀態碼, 標頭, 內容)。"""

    def __init__(self, routes):
        self.seen = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.seen.append((self.path, self.headers.get("Host"), self.headers.get("Cookie")))
                code, headers, body = routes[self.path.split("?")[0]]
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                if "Content-Length" not in headers:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(body)

            do_HEAD = do_GET

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()


class QueueApp:
    """只含佇列邏輯的 App（不建立視窗）。"""
    _run_job = gui.App._run_job
    _exec = gui.App._exec
    _popen = gui.App._popen
    _cancel_job = gui.App._cancel_job
    _acquire_browser = gui.App._acquire_browser
    _analyze_job = gui.App._analyze_job
    _collect_files = gui.App._collect_files
    _dispatcher = gui.App._dispatcher
    _apply_rename = gui.App._apply_rename
    _existing_files = gui.App._existing_files
    stop_all = gui.App.stop_all
    add_media_jobs = gui.App.add_media_jobs
    _reset = gui.App._reset

    def _add_job(self, url, playlist, kind, title="", media=None):
        j = gui.Job(len(self.jobs) + 1, url, playlist, kind, title=title, media=media)
        self.jobs[j.id] = j
        self.order.append(j.id)
    _short_err = staticmethod(gui.App._short_err)

    def __init__(self):
        self.lock, self.browser_lock, self.proc_lock = threading.Lock(), threading.Lock(), threading.Lock()
        self.active, self.running, self.jobs, self.order, self.s = 1, True, {}, [], {}
        self.status = self.btn_start = mock.Mock()
    _refresh = _render = log = ui = _save_queue = _update_total = _notify = open_out = _refilter = quiet


PYEXE = sys.executable
SLEEP = [PYEXE, "-c", "import time; time.sleep(60)"]


def opts(**kw):
    return dict(core.load_settings(), out_dir=str(Path(_TMP) / "out"), **kw)


def wait_proc(j):
    end = time.time() + 5
    while not j.proc and time.time() < end:
        time.sleep(0.02)
    return j.proc


class StopTests(unittest.TestCase):
    def test_cancelled_queued_job_never_keeps_browser_lock(self):
        for delay in (0.05, 0.3, 0.55):
            with self.subTest(delay=delay):
                app, j = QueueApp(), gui.Job(1, "https://example.com/x", False, "video", engine_pref="sniff")
                app.browser_lock.acquire()
                t = threading.Thread(target=app._run_job, args=(j, opts()))
                t.start()
                time.sleep(delay)
                app._cancel_job(j)
                app.browser_lock.release()
                t.join(5)
                self.assertFalse(app.browser_lock.locked())
                self.assertEqual(j.status, "已取消")

    def test_cancel_before_start_launches_nothing(self):
        app, j = QueueApp(), gui.Job(1, "https://example.com/x", False, "video", engine_pref="module")
        app._cancel_job(j)
        with mock.patch.object(gui.subprocess, "Popen") as popen:
            app._run_job(j, opts())
        popen.assert_not_called()
        self.assertEqual(j.status, "已取消")

    def test_stop_kills_running_process(self):
        app, j = QueueApp(), gui.Job(1, "https://example.com/x", False, "video", engine_pref="module")
        with mock.patch.object(engine, "engine_cmd", return_value=SLEEP):
            t = threading.Thread(target=app._run_job, args=(j, opts()))
            t.start()
            proc = wait_proc(j)
            app._cancel_job(j)
            t.join(10)
        self.assertIsNotNone(proc.poll())
        self.assertEqual(j.status, "已取消")

    def test_stopped_analysis_does_not_poison_next_download(self):
        app, j = QueueApp(), gui.Job(1, "https://example.com/x", False, "video", engine_pref="module")
        j._prev_status, j.status = "等待中", "分析中"
        app._cancel_job(j)
        app._analyze_job(j, opts())
        self.assertEqual((j.status, j.note), ("等待中", "分析已取消"))
        app.jobs, app.order, app.active = {1: j}, [1], 0
        with mock.patch.object(engine, "engine_cmd", return_value=[PYEXE, "-c", "pass"]):
            app._dispatcher(opts())
        self.assertEqual(j.status, "完成")

    def test_stop_during_plain_analysis(self):
        app, j = QueueApp(), gui.Job(1, "https://example.com/x", False, "video")
        j._prev_status, j.status = "等待中", "分析中"
        with mock.patch.object(core, "find_file", return_value=None), \
                mock.patch.object(core, "self_cmd", return_value=SLEEP):
            t = threading.Thread(target=app._analyze_job, args=(j, opts()))
            t.start()
            wait_proc(j)
            app._cancel_job(j)
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(j.note, "分析已取消")

    def test_cookies_are_not_saved(self):
        media = {"url": "u", "cookies": [{"name": "sid", "value": "SECRET"}]}
        j = gui.Job(1, "u", False, "media", media=media)
        self.assertNotIn("SECRET", json.dumps(j.to_dict()))
        self.assertTrue(j.to_dict()["media"]["cookies_dropped"])
        self.assertEqual(j.media["cookies"][0]["value"], "SECRET")   # 這次執行仍可使用

    def test_rename_keeps_subtitle_language(self):
        d = Path(tempfile.mkdtemp(dir=_TMP))
        files = [d / "Movie.en.vtt", d / "Movie.zh-TW.vtt"]
        for f in files:
            f.write_text("x")
        j = gui.Job(1, "u", False, "video", custom_name="New", files=[str(f) for f in files])
        QueueApp()._apply_rename(j)
        self.assertEqual([Path(f).name for f in j.files], ["New.en.vtt", "New.zh-TW.vtt"])
        (d / "Other.en.vtt").write_text("taken")
        j.custom_name = "Other"
        QueueApp()._apply_rename(j)
        self.assertEqual([Path(f).name for f in j.files], ["Other (2).en.vtt", "Other (2).zh-TW.vtt"])
        self.assertEqual((d / "Other.en.vtt").read_text(), "taken")

    def test_nothing_is_dispatched_after_stop_all(self):
        app, j = QueueApp(), gui.Job(1, "u", False, "video")
        app.jobs, app.order, app.active, started = {1: j}, [1], 0, []
        app._run_job = lambda *a: started.append(a)
        app.lock.acquire()   # 派工執行緒已通過 while 檢查、正要挑選工作
        t = threading.Thread(target=app._dispatcher, args=(opts(),))
        t.start()
        time.sleep(0.1)
        s = threading.Thread(target=app.stop_all)
        app.running = False
        s.start()
        app.lock.release()
        t.join(5)
        s.join(5)
        self.assertEqual((started, j.status), ([], "等待中"))

    def test_resniffing_restores_dropped_cookies(self):
        app = QueueApp()
        j = gui.Job(1, "u", False, "media", status="失敗", media={"url": "u", "title": "T", "cookies_dropped": True})
        app.jobs, app.order = {1: j}, [1]
        fresh = {"url": "u", "title": "T", "cookies": [{"name": "sid", "value": "1"}]}
        self.assertEqual(app.add_media_jobs([fresh], start=False), 1)
        self.assertEqual((j.media, j.status, len(app.jobs)), (fresh, "等待中", 1))

    def test_resniffing_without_cookies_can_be_repeated(self):
        app = QueueApp()
        j = gui.Job(1, "u", False, "media", status="失敗", media={"url": "u", "cookies_dropped": True})
        app.jobs, app.order = {1: j}, [1]
        app.add_media_jobs([{"url": "u", "cookies": []}], start=False)
        self.assertTrue(j.media["cookies_dropped"])
        fresh = {"url": "u", "cookies": [{"name": "sid", "value": "1"}]}
        app.add_media_jobs([fresh], start=False)
        self.assertEqual(j.media, fresh)

    def test_same_url_from_another_page_becomes_its_own_job(self):
        app, old = QueueApp(), {"url": "u", "page_url": "https://y/a", "title": "A", "cookies_dropped": True}
        j = gui.Job(1, "u", False, "media", status="失敗", media=old)
        app.jobs, app.order = {1: j}, [1]
        other = {"url": "u", "page_url": "https://y/b", "title": "B", "cookies": [1]}
        self.assertEqual(app.add_media_jobs([other], start=False), 1)
        self.assertEqual((j.media, app.jobs[2].media), (old, other))
        self.assertEqual(app.add_media_jobs([other], start=False), 0)   # 再按一次不會重複加入

    def test_resniffing_does_not_reset_a_job_that_just_started(self):
        app, old = QueueApp(), {"url": "u", "cookies_dropped": True}
        j = gui.Job(1, "u", False, "media", media=old)
        app.jobs, app.order = {1: j}, [1]
        app.lock.acquire()   # 派工執行緒正要啟動這個工作
        t = threading.Thread(target=app.add_media_jobs, args=([{"url": "u", "cookies": [1]}], False))
        t.start()
        time.sleep(0.2)
        j.status = "準備中"
        app.lock.release()
        t.join(5)
        self.assertEqual((j.status, j.media), ("準備中", old))


class UpdateTests(unittest.TestCase):
    def setUp(self):
        for d in (core.BIN_DIR, core.PYLIB_DIR):
            for f in d.iterdir():
                f.unlink()

    def test_truncated_download_is_rejected(self):
        with Server({"/f": (200, {"Content-Length": "1000000"}, b"x" * 1000)}) as s, \
                mock.patch.object(core, "_dl_powershell", side_effect=RuntimeError("skip")):
            dst = Path(_TMP) / "f.bin"
            with self.assertRaises(RuntimeError):   # HTTP/1.0 送完就關閉連線，等同中途斷線
                core.download(f"http://127.0.0.1:{s.port}/f", dst, log=quiet)
            self.assertFalse(dst.exists())

    def test_hash_is_checked(self):
        with Server({"/f": (200, {}, b"hello")}) as s, \
                mock.patch.object(core, "_dl_powershell", side_effect=RuntimeError("skip")):
            url, dst = f"http://127.0.0.1:{s.port}/f", Path(_TMP) / "h.bin"
            core.download(url, dst, log=quiet, sha256=hashlib.sha256(b"hello").hexdigest())
            self.assertEqual(dst.read_bytes(), b"hello")
            dst.unlink()
            with self.assertRaises(RuntimeError):
                core.download(url, dst, log=quiet, sha256="0" * 64)
            self.assertFalse(dst.exists())

    def test_certifi_fallback_is_tried(self):
        err = urllib.error.URLError(ssl.SSLCertVerificationError("bad"))
        with mock.patch.object(core, "_ssl_contexts", return_value=iter([1, 2])), \
                mock.patch.object(core.urllib.request, "urlopen", side_effect=err) as uo:
            with self.assertRaises(urllib.error.URLError):
                core._dl_urllib("https://x.invalid", Path(_TMP) / "x")
        self.assertEqual(uo.call_count, 2)

    def test_broken_exe_is_rolled_back(self):
        for key, vfn in (("deno", core.ver_deno), ("ffmpeg", core.ver_ffmpeg)):
            f = core.BIN_DIR / f"{key}.exe"
            with self.subTest(key=key, had_old=True):
                f.write_bytes(b"OLD")
                with self.assertRaises(RuntimeError):
                    core.safe_update(key, lambda **k: f.write_bytes(b"broken"), vfn, log=quiet)
                self.assertEqual(f.read_bytes(), b"OLD")
            f.unlink()
            with self.subTest(key=key, had_old=False):
                with self.assertRaises(RuntimeError):
                    core.safe_update(key, lambda **k: f.write_bytes(b"broken"), vfn, log=quiet)
                self.assertFalse(f.exists())

    def test_version_output(self):
        with mock.patch.object(core, "find_file", return_value=Path("x")):
            for out, fn, want in (("ffmpeg version N-1-g2 Copyright", core.ver_ffmpeg, "N-1-g2"),
                                  ("deno 2.6.1 (stable)", core.ver_deno, "deno 2.6.1 (stable)")):
                with mock.patch.object(core, "run_capture", return_value=(0, out)):
                    self.assertEqual(fn(), want)
                with mock.patch.object(core, "run_capture", return_value=(1, out)):
                    self.assertTrue(core._bad(fn()))

    def test_broken_ffprobe_is_reported(self):
        for f in ("ffmpeg.exe", "ffprobe.exe"):
            (core.BIN_DIR / f).write_bytes(b"x")

        def run(cmd, **_k):
            return (1, "bad") if "ffprobe" in cmd[0] else (0, "ffmpeg version 9 Copyright")
        with mock.patch.object(core, "run_capture", side_effect=run):
            self.assertTrue(core._bad(core.ver_ffmpeg()))
        with mock.patch.object(core, "run_capture", return_value=(0, "ffmpeg version 9 Copyright")):
            self.assertEqual(core.ver_ffmpeg(), "9")

    def test_ffmpeg_package_must_contain_both_programs(self):
        def fake(_url, dest, *_a, **_k):
            with zipfile.ZipFile(dest, "w") as z:
                for n in names:
                    z.writestr(f"x/bin/{n}", "x")
            return dest
        with mock.patch.object(core, "download", side_effect=fake), \
                mock.patch.object(core, "ver_ffmpeg", return_value="9"):
            names = ["ffmpeg.exe"]
            with self.assertRaises(RuntimeError):
                core.upd_ffmpeg(log=quiet)
            names = ["ffmpeg.exe", "ffprobe.exe"]
            core.upd_ffmpeg(log=quiet)

    def test_pytubefix_version_needs_the_downloader_classes(self):
        from ytbatch import ptf_engine
        stub = types.ModuleType("pytubefix")
        stub.__version__ = "9"
        with mock.patch.dict(sys.modules, {"pytubefix": stub}), mock.patch.object(ptf_engine, "_install_deno_shim", quiet):
            with self.assertRaises(ImportError):
                ptf_engine.main(["--version"])

    def test_corrupt_module_zip_is_reported(self):
        for fname, fn in (("yt_dlp.zip", core.ver_ytdlp_module), ("yt_dlp_ejs.zip", core.ver_ytdlp_module),
                          ("pytubefix.zip", core.ver_pytubefix)):
            with self.subTest(fname=fname):
                f = core.PYLIB_DIR / fname
                f.write_bytes(b"not a zip")
                self.assertTrue(core._bad(fn()))
                f.unlink()

    def test_module_zip_check_is_not_cached(self):
        f = core.PYLIB_DIR / "pytubefix.zip"
        for good in (True, False, True):
            with zipfile.ZipFile(f, "w") as z:
                z.writestr("pytubefix/__init__.py" if good else "other/__init__.py", "__version__ = '9'")
            self.assertEqual(core._zip_problem(f, "pytubefix") is None, good)

    def test_missing_webview2_runtime_is_not_an_update_failure(self):
        (core.BIN_DIR / "WebView2Loader.dll").write_bytes(b"x")
        with mock.patch.object(webview2, "runtime_version", return_value=None):
            self.assertFalse(core._bad(core.ver_webview2()))

    def test_webview2_user_registry_path(self):
        import winreg
        seen = []

        def fail(_root, key):
            seen.append(key)
            raise OSError
        with mock.patch.object(winreg, "OpenKey", side_effect=fail):
            webview2.runtime_version()
        self.assertIn("WOW6432Node", seen[0])
        self.assertTrue(seen[1].startswith("SOFTWARE\\Microsoft\\"))


class UrlTests(unittest.TestCase):
    def test_strip_playlist_keeps_encoding(self):
        self.assertEqual(engine.strip_playlist("https://e.com/watch?v=a%26b&q=x%20y%2Bz&list=PL1&t=1&t=2&index=3"),
                         "https://e.com/watch?v=a%26b&q=x%20y%2Bz&t=1&t=2")

    def test_fullwidth_punctuation_ends_url(self):
        self.assertEqual(engine.extract_urls("（https://youtu.be/a）。https://youtu.be/b。後面 https://youtu.be/c！"),
                         ["https://youtu.be/a", "https://youtu.be/b", "https://youtu.be/c"])
        self.assertEqual(engine.extract_urls("［https://youtu.be/a］https://youtu.be/b．"),
                         ["https://youtu.be/a", "https://youtu.be/b"])
        self.assertEqual(engine.extract_urls("https://e.com/影片?x=%E3%80%82"), ["https://e.com/影片?x=%E3%80%82"])

    def test_brackets_inside_a_url_are_kept(self):
        self.assertEqual(engine.extract_urls("https://e.com/影片（上）.mp4 看https://youtu.be/a（很好看）喔【https://youtu.be/b】"),
                         ["https://e.com/影片（上）.mp4", "https://youtu.be/a", "https://youtu.be/b"])

        self.assertEqual(engine.extract_urls("https://e.com/影片［上］.mp4 ［https://youtu.be/a］"),
                         ["https://e.com/影片［上］.mp4", "https://youtu.be/a"])
        both = [f"https://e.com/課程/【入門】第一章/0{i}.mp4" for i in (1, 2)]
        self.assertEqual(engine.extract_urls("\n".join(both)), both)
        self.assertEqual(engine.extract_urls("；".join(both)), both)
        both = [f"https://e.com/你的名字。/{n}.mp4" for n in ("預告", "正片")]
        self.assertEqual(engine.extract_urls("\n".join(both)), both)
        paths = ("你的名字。預告.mp4", "你的名字。.mp4", "你的名字。?id=1", "你的名字。/【中字】預告.mp4", "【中字】你的名字。/預告.mp4",
                 "訪談（上.mp4", "《特輯《上》版》.mp4", "訪談！/%E9%A0%90%E5%91%8A?id=1", "訪談！第一集.m2ts", "訪談！第一集.3gp")
        for u in (f"https://e.com/{p}" for p in paths):
            self.assertEqual(engine.extract_urls(f"{u}\n（{u}）\n{u}。https://youtu.be/a（很好看）喔https://youtu.be/b！"),
                             [u, "https://youtu.be/a", "https://youtu.be/b"])
        for folder in ("課程/【入門】第一章", "課程（上）/【入門】第一章", "課程（上）/（下）/【入門】第一章"):
            both = [f"https://e.com/{folder}/play?id={i}" for i in (1, 2)]
            self.assertEqual(engine.extract_urls("\n".join(both)), both)
        self.assertEqual(engine.extract_urls("https://youtu.be/a（好看/OK）https://youtu.be/b（1/2）（https://youtu.be/c）好/OK"),
                         ["https://youtu.be/a", "https://youtu.be/b", "https://youtu.be/c"])
        for path in ("課程/【入門】Python3/{}", "課程/【入門】2025/{}", "課程/【入門】2025/{}.html", "課程/【入門】第一章/_{}.html",
                     "課程/【入門】第一章-{}.html", "課程/【入門】第{}章.php?x", "課程/【入門】第一章#t{}", "課程/【入門】第一章?{}",
                     "Let’s-Go/{}.html", "Let’s【Go】/{}", "l’été/{}", "Let’s-Go-{}"):
            both = ["https://e.com/" + path.format(i) for i in ("01", "02")]
            self.assertEqual(engine.extract_urls("\n".join(both)), both)
        u = "https://web.archive.org/web/2020/https://e.com/a.mp4"
        self.assertEqual(engine.extract_urls(u), [u])
        for o, c in ("（）", "［］", "｛｝", "【】", "《》", "〈〉", "「」", "『』", "“”", "‘’"):
            u = f"https://e.com/{o}訪談{c}第一集.mp4"
            self.assertEqual(engine.extract_urls(f"{u} {o}https://youtu.be/a{c}https://youtu.be/b{o}好看{c}"),
                             [u, "https://youtu.be/a", "https://youtu.be/b"])
        for mark in "．！？；：…":
            u = f"https://e.com/訪談{mark}第一集.mp4"
            self.assertEqual(engine.extract_urls(f"{u} https://youtu.be/a{mark}https://youtu.be/b{mark}好看"),
                             [u, "https://youtu.be/a", "https://youtu.be/b"])
        for u in ("https://e.com/驚喜！/index.m3u8", "https://e.com/《訪談》第一集.wmv", "https://e.com/【中字】訪談.mp4", "https://e.com/【中字】訪談（上）.mp4?x=1", "https://e.com/【中字】/1"):
            self.assertEqual(engine.extract_urls(f"看 {u} 喔"), [u])
        self.assertEqual(engine.extract_urls("https://youtu.be/a【第一集】https://youtu.be/b（第二集）。"),
                         ["https://youtu.be/a", "https://youtu.be/b"])

    def test_percent_in_custom_name(self):
        import yt_dlp
        args = engine.build_args(opts(), "https://e.com/v", False, "exe", name="50% off %(id)s")
        tpl = args[args.index("-o") + 1]
        with yt_dlp.YoutubeDL({"outtmpl": tpl, "quiet": True}) as y:
            self.assertEqual(Path(y.prepare_filename({"id": "ID", "title": "T", "ext": "mp4"})).name,
                             "50% off %(id)s.mp4")

    def test_media_key(self):
        k = sites.media_key
        self.assertNotEqual(k("https://c/v.mp4?id=1"), k("https://c/v.mp4?id=2"))
        self.assertEqual(k("https://c/v.mp4?id=1&token=a&expires=5"), k("https://c/v.mp4?token=b&id=1"))
        self.assertEqual(k("https://c/42.mp4?access_token=A"), k("https://c/42.mp4?access_token=B"))
        self.assertEqual(k("https://c/v.mp4?sv=1&st=a&se=b&sr=b&sp=r&sig=x"), k("https://c/v.mp4?sv=1&st=c&se=d&sr=b&sp=r&sig=y"))
        self.assertNotEqual(k("https://c/v.mp4?se=1"), k("https://c/v.mp4?se=2"))   # 不是 SAS：可能是季數
        self.assertEqual(k("https://c/l.m3u8?id=1&_HLS_msn=100&_HLS_part=1"), k("https://c/l.m3u8?id=1&_HLS_msn=101"))
        self.assertEqual(k("https://c/v.mp4?b=1&a=2"), k("https://c/v.mp4?a=2&b=1"))
        self.assertNotEqual(k("https://c/v.mp4?id=A&id=B"), k("https://c/v.mp4?id=B&id=A"))
        self.assertNotEqual(k("https://c/v.mp4?a=1&id=A&id=B"), k("https://c/v.mp4?a%3D1%26id=A&id=B"))
        self.assertNotEqual(k("https://c/v.mp4?id=A&%69d=B"), k("https://c/v.mp4?%69d=B&id=A"))

    def test_same_page(self):
        s = live._same_page
        self.assertFalse(s("https://y/watch?v=A", "https://y/watch?v=B"))
        self.assertFalse(s("https://y/watch?v=A", "https://y/watch"))
        self.assertFalse(s("https://y/watch?id=1", "https://y/watch"))
        self.assertFalse(s("https://y/watch?id=A&id=C", "https://y/watch?id=B&id=C"))
        self.assertTrue(s("https://y/watch?v=A", "https://y/watch?v=A&t=30&foo=1"))
        self.assertTrue(s("https://y/p", "https://y/p/?autoplay=1"))


class SnifferTests(unittest.TestCase):
    def setUp(self):
        self.s = live.LiveSniffer(quiet)
        self.s._probe = quiet

    def _page(self, url):
        self.s.sessions["S"] = {"target": "T", "type": "page", "parent": None}
        self.s.targets["T"] = {"url": url, "title": "t", "type": "page"}

    def test_media_items(self):
        self._page("https://y/watch?v=A")

        def found(u):
            self.s._found(u, "影片", "", 1, "S", "r")
        found("https://c/v.mp4?id=1&token=a")
        found("https://c/v.mp4?id=1&token=b")
        self.assertEqual([i.url for i in self.s.items.values()], ["https://c/v.mp4?id=1&token=b"])
        found("https://c/v.mp4?id=2")
        self.assertEqual(len(self.s.items), 2)
        self._page("https://y/watch?v=B")
        found("https://c/v.mp4?id=1&token=c")   # 只差 token，但是另一個影片頁
        self.assertEqual(len(self.s.items), 3)

    def test_hls_branches_are_still_grouped(self):
        self.s._found("https://c/m.m3u8", "HLS", "", None, None, "1")
        self.s._found("https://c/720.m3u8?session=9", "HLS", "", None, None, "2")
        master = self.s.items["c/m.m3u8"]
        with mock.patch.object(self.s, "_fetch", return_value=""):
            self.s._parse_hls(master, "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n720.m3u8\n"
                                      "#EXT-X-STREAM-INF:BANDWIDTH=2\n1080.m3u8\n"
                                      "#EXT-X-STREAM-INF:BANDWIDTH=9\nfile:///C:/x\n")
        self.s._found("https://c/1080.m3u8?session=9", "HLS", "", None, None, "3")
        self.assertEqual([i.child_of for i in self.s.items.values()], [None, master.id, master.id])
        self.assertEqual(len(master.variants), 2)

    def test_hls_branch_parameters(self):
        b = live._is_branch
        self.assertTrue(b("https://c/720.m3u8?id=A&session=9", "https://c/720.m3u8?id=A"))
        self.assertTrue(b("https://c/720.m3u8?id=A&token=2", "https://c/720.m3u8?id=A&token=1"))
        self.assertFalse(b("https://c/720.m3u8?id=B&session=9", "https://c/720.m3u8?id=A"))
        self.assertFalse(b("https://c/720.m3u8", "https://c/720.m3u8?id=A"))

    def test_cookie_scope(self):
        host = {"name": "a", "value": "1", "domain": "e.com", "path": "/", "secure": False}
        wide = dict(host, domain=".e.com")
        ok = live._cookie_applies
        self.assertTrue(ok(host, "http://e.com/x"))
        self.assertFalse(ok(host, "http://v.e.com/x"))
        self.assertTrue(ok(wide, "http://v.e.com/x"))
        self.assertFalse(ok(wide, "http://note.com/x"))
        self.assertFalse(ok(dict(host, secure=True), "http://e.com/x"))
        self.assertTrue(ok(dict(host, secure=True), "https://e.com/x"))
        self.assertFalse(ok(dict(host, path="/acc"), "http://e.com/account"))
        self.assertTrue(ok(dict(host, path="/acc"), "http://e.com/acc/1"))

    def test_downloader_cookie_scope(self):
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True}) as y:
            browser.set_cookies(y, [{"name": "h", "value": "1", "domain": "e.com"},
                                    {"name": "w", "value": "1", "domain": ".e.com"}])
            self.assertEqual(y.cookiejar.get_cookie_header("https://e.com/").count("="), 2)
            self.assertEqual(y.cookiejar.get_cookie_header("https://v.e.com/"), "w=1")

    def test_fetch_refuses_local_files_and_rescopes_redirects(self):
        it = live.MediaItem(1, "https://a/m.m3u8", "HLS")
        self.s.call = lambda *a, **k: {"cookies": [{"name": "sid", "value": "1", "domain": "127.0.0.1", "path": "/"}]}
        p = Path(_TMP) / "local.txt"
        p.write_text("LOCAL")
        with self.assertRaises(ValueError):
            self.s._fetch(it, p.as_uri())
        routes = {"/end": (200, {}, b"ok"), "/file": (302, {"Location": p.as_uri()}, b"")}
        with Server(routes) as s:
            routes["/go"] = (302, {"Location": f"http://localhost:{s.port}/end"}, b"")
            routes["/same"] = (302, {"Location": "/end"}, b"")
            base = f"http://127.0.0.1:{s.port}"
            self.assertEqual(self.s._fetch(it, base + "/go"), "ok")
            self.assertEqual([c for _, _, c in s.seen], ["sid=1", None])
            s.seen.clear()
            self.assertEqual(self.s._fetch(it, base + "/same"), "ok")
            self.assertEqual([c for _, _, c in s.seen], ["sid=1", "sid=1"])
            with self.assertRaises((ValueError, urllib.error.URLError)):
                self.s._fetch(it, base + "/file")


class SiteEngineTests(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp(dir=_TMP))

        class FakeYDL:
            def __init__(self, o, session=None):
                self.dir = Path(o["outtmpl"]).parent

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def process_ie_result(self, info, download=True):
                info["do"](self.dir)
        for p in (mock.patch.object(browser, "SessionYDL", FakeYDL), mock.patch.object(browser, "set_cookies", quiet),
                  mock.patch.object(core, "find_file", return_value=Path("C:/x/ffmpeg.exe")),
                  mock.patch.object(site_engine, "_out", quiet),
                  mock.patch("ytbatch.sites.media_repair.verify_video",
                             return_value={"codec": "h264", "width": 9, "height": 9, "audio": True})):
            p.start()
            self.addCleanup(p.stop)

    def dl(self, do, key="k", mode="none"):
        cap = types.SimpleNamespace(headers={}, session=None, cookies=[])
        o = dict(opts(), out_dir=str(self.out), site_sub_mode=mode)
        return site_engine._download({"title": "Movie", "subtitles": {"en": 1}, "do": do}, cap, {}, o, key, None,
                                     threading.Event())

    def test_subtitle_only_keeps_languages(self):
        def subs(d):
            for lang in ("en", "zh-TW"):
                (d / f"Movie [i.1].{lang}.vtt").write_text(lang)
        self.assertEqual(sorted(p.name for p in self.dl(subs, mode="only")), ["Movie.en.vtt", "Movie.zh-TW.vtt"])
        self.assertEqual(sorted(p.name for p in self.dl(subs, mode="only")),
                         ["Movie (2).en.vtt", "Movie (2).zh-TW.vtt"])

    def test_parallel_jobs_with_same_key_and_title(self):
        gate, res = threading.Barrier(4), {}

        def run(n):
            def do(d):
                (d / f"Movie [{n}].mp4").write_text(n)
                gate.wait(5)
            res[n] = [p.read_text() for p in self.dl(do)]
        ts = [threading.Thread(target=run, args=(n,)) for n in "abcd"]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
        self.assertEqual(res, {n: [n] for n in "abcd"})
        self.assertEqual(len(list(self.out.glob("*.mp4"))), 4)
        self.assertFalse((self.out / ".univdl-parts").exists())

    def test_failed_download_resumes_in_same_folder(self):
        dirs = []

        def fail(d):
            dirs.append(d)
            (d / "x.part").write_text("half")
            raise RuntimeError("net")

        def finish(d):
            dirs.append((d, (d / "x.part").exists()))
            (d / "Movie [a].mp4").write_text("a")
        with self.assertRaises(RuntimeError):
            self.dl(fail)
        self.dl(finish)
        self.assertEqual(dirs[1], (dirs[0], True))

    def test_media_identity_for_resuming(self):
        def ident(token, title, src, page_title=""):
            return site_engine._media_id({"url": f"https://c/play?token={token}", "title": title, "page_title": page_title},
                                         {"id": "x", "title": "t", "formats": [
                                             {"format_id": "0", "url": f"https://cdn/{src}?token={token}", "ext": "mp4"}]}, {})
        first = ident("A", "EP1", "x.mp4")
        self.assertEqual(first, ident("B", "EP1", "x.mp4"))                       # token 更新
        self.assertEqual(first, ident("A", "EP1 (720p)", "x.mp4", page_title="EP1"))   # 多選時的標題後綴
        self.assertNotEqual(first, ident("B", "EP2", "x.mp4"))
        self.assertNotEqual(first, ident("B", "EP1 (影片)", "x.mp4"))
        self.assertNotEqual(first, ident("B", "EP1", "y.mp4"))

    def test_only_the_downloaded_source_matters_for_resuming(self):
        def ident(mode, quality="最佳", **moved):
            hosts = {"480": "c1", "1080": "c1", "aud": "c1"} | moved
            fmts = [{"format_id": k, "url": f"https://{hosts[k]}/{k}.m3u8", "ext": "mp4", "protocol": "m3u8_native",
                     **({"vcodec": "none", "acodec": "mp4a", "abr": 128} if k == "aud" else
                        {"vcodec": "avc1", "acodec": "none", "height": int(k), "tbr": int(k)})} for k in hosts]
            return site_engine._media_id({"url": "https://c/m.m3u8", "title": "T"},
                                         {"id": "x", "title": "t", "formats": fmts}, {"mode": mode, "v_quality": quality})
        for mode, quality, unused in (("video", "最佳", "480"), ("video", "h:480", "1080"), ("audio", "最佳", "1080")):
            with self.subTest(mode=mode, quality=quality):
                self.assertEqual(ident(mode, quality), ident(mode, quality, **{unused: "c2"}))
                self.assertNotEqual(ident(mode, quality), ident(mode, quality, aud="c2"))

    def test_resume_prefers_the_unfinished_folder(self):
        parent = self.out / ".univdl-parts"
        with site_engine._claim_workdir(parent, "k") as a, site_engine._claim_workdir(parent, "k") as b:
            self.assertEqual((a.name, b.name), ("k", "k-2"))
            b.mkdir()
            (b / "job.json").write_text("{}")
        with site_engine._claim_workdir(parent, "k") as c:
            self.assertEqual(c.name, "k-2")

    def test_parent_folder_removed_while_claiming(self):
        parent, real, calls = self.out / ".univdl-parts", open, []

        def racing_open(*a, **k):
            if not calls:
                calls.append(1)
                parent.rmdir()
            return real(*a, **k)
        with mock.patch.object(site_engine, "open", racing_open, create=True):
            with site_engine._claim_workdir(parent, "k") as d:
                self.assertEqual(d.name, "k")


class AudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        b = io.BytesIO()
        with wave.open(b, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\0\1" * 16000)
        cls.body = b.getvalue()

    def test_resolve(self):
        with Server({"/s.wav": (200, {"Content-Type": "audio/wav"}, self.body)}) as s:
            cap = browser.Capture("t", {f"http://127.0.0.1:{s.port}/s.wav": {}}, {}, {}, [])
            with self.assertRaises(RuntimeError):
                browser.resolve(cap, threading.Event(), quiet)
            self.assertEqual(browser.resolve(cap, threading.Event(), quiet, audio_ok=True)["title"], "t")

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_sniffed_audio_end_to_end(self):
        for mode, want in (("video", ".wav"), ("audio", ".mp3")):
            with self.subTest(mode=mode), Server({"/s.wav": (200, {"Content-Type": "audio/wav"}, self.body)}) as s:
                out = Path(tempfile.mkdtemp(dir=_TMP))
                url = f"http://127.0.0.1:{s.port}/s.wav"
                job = {"opts": dict(opts(), mode=mode, out_dir=str(out)), "url": url,
                       "media": {"url": url, "kind": "音訊", "title": "Song", "page_url": f"http://127.0.0.1:{s.port}/"}}
                log = []
                with mock.patch.object(site_engine, "_out", log.append):
                    rc = site_engine.main(["--json", json.dumps(job)])
                self.assertEqual(rc, 0, "\n".join(log))
                self.assertEqual([p.name for p in out.iterdir()], [f"Song{want}"])

    def _run_media(self, s, out, extra=None, **media):
        url = f"http://127.0.0.1:{s.port}/s.wav?access_token=SECRET"
        job = {"opts": dict(opts(), mode="video", out_dir=str(out), **(extra or {})), "url": url,
               "media": dict({"url": url, "kind": "HLS", "title": "Song", "page_url": "http://127.0.0.1/"}, **media)}
        log = []
        with mock.patch.object(site_engine, "_out", log.append):
            return site_engine.main(["--json", json.dumps(job)]), log

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_audio_only_stream_not_labelled_as_audio(self):
        with Server({"/s.wav": (200, {"Content-Type": "audio/wav"}, self.body)}) as s:
            out = Path(tempfile.mkdtemp(dir=_TMP))
            rc, log = self._run_media(s, out)
            self.assertEqual((rc, [p.name for p in out.iterdir()]), (0, ["Song.wav"]), "\n".join(log))

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_partial_file_name_does_not_depend_on_the_title(self):
        names, real = [], browser.SessionYDL.process_ie_result

        def spy(ydl, info, download=True, extra_info=None):
            if download:
                names.append(Path(ydl.prepare_filename(info)).name)
            return real(ydl, info, download, extra_info)
        with Server({"/s.wav": (200, {"Content-Type": "audio/wav"}, self.body)}) as s, \
                mock.patch.object(browser.SessionYDL, "process_ie_result", spy):
            for title in ("Song", "Song (720p)"):
                out = Path(tempfile.mkdtemp(dir=_TMP))
                rc, log = self._run_media(s, out, title=title)
                self.assertEqual((rc, [p.name for p in out.iterdir()]), (0, [f"{title}.wav"]), "\n".join(log))
        self.assertEqual(set(names), {"media.wav"})

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_subtitle_only_mode_does_not_download_audio(self):
        with Server({"/s.wav": (200, {"Content-Type": "audio/wav"}, self.body)}) as s:
            out = Path(tempfile.mkdtemp(dir=_TMP))
            rc, _ = self._run_media(s, out, {"site_sub_mode": "only"}, kind="音訊")
            self.assertEqual((rc, [p for p in out.rglob("*") if p.is_file()]), (1, []))

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_media_url_is_not_written_to_job_file(self):
        seen = []

        def stop(job, *a):
            seen.extend(a)
            return []
        with Server({"/s.wav": (200, {"Content-Type": "audio/wav"}, self.body)}) as s, \
                mock.patch.object(site_engine, "_download_in", stop):
            self._run_media(s, Path(tempfile.mkdtemp(dir=_TMP)))
        resume_key = next(x for x in seen if isinstance(x, str) and "|" in x)
        self.assertNotIn("SECRET", resume_key)


if __name__ == "__main__":
    unittest.main(verbosity=1)
