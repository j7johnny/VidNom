"""連結解析、各引擎參數產生、內建 Python 引擎進入點。"""
from __future__ import annotations

import importlib.machinery
import json
import re
import sys
from urllib.parse import parse_qs, urlparse

from . import core

URL_RE = re.compile(r"https?://[^\s<>\"'，、]+", re.I)


def extract_urls(text: str) -> list[str]:
    seen, out = set(), []
    for u in URL_RE.findall(text):
        u = u.rstrip(").,;]")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def classify(url: str) -> tuple[str, str | None]:
    """回傳 (kind, playlist_id)；kind = video / playlist / mixed / channel。"""
    try:
        p = urlparse(url)
    except ValueError:
        return "video", None
    host = (p.hostname or "").lower()
    q = parse_qs(p.query)
    lst = (q.get("list") or [None])[0]
    if "youtube" in host or "youtu.be" in host:
        path = p.path.rstrip("/")
        if lst:
            has_video = bool(q.get("v")) or "youtu.be" in host or path.startswith(("/shorts/", "/embed/"))
            return ("mixed" if has_video else "playlist"), lst
        if path.startswith(("/@", "/channel/", "/c/", "/user/")):
            return "channel", None
        return "video", None
    if lst:
        return "playlist", lst
    return "video", None


def strip_playlist(url: str) -> str:
    """只下載單支影片：去掉 list/index 參數。"""
    p = urlparse(url)
    q = parse_qs(p.query)
    for k in ("list", "index", "start_radio", "pp"):
        q.pop(k, None)
    query = "&".join(f"{k}={v[0]}" for k, v in q.items())
    return p._replace(query=query).geturl()


QUALITY_H = {"最佳": None, "2160p (4K)": 2160, "1440p (2K)": 1440, "1080p": 1080,
             "720p": 720, "480p": 480, "360p": 360}


def height_of(label) -> int | None:
    """畫質標籤 → 最高高度；支援分析後指定的「h:288」這類任意高度。"""
    if isinstance(label, str) and label.startswith("h:") and label[2:].isdigit():
        return int(label[2:])
    return QUALITY_H.get(label)


AUDIO_Q = {"最佳": "0", "320 kbps": "320K", "256 kbps": "256K", "192 kbps": "192K", "128 kbps": "128K"}


# ---------------------------------------------------------------- 引擎登錄表
# id: (顯示名稱, 說明)
ENGINES = {
    "site": ("網站解析（內嵌瀏覽器）", "Javrate、JavHDPorn、BestJavPorn 等有專屬規則的網站：以內嵌 WebView2 在背景解析播放器（不顯示任何視窗），最高畫質、字幕、續傳、分段修復與解碼驗證"),
    "exe": ("yt-dlp.exe", "官方獨立執行檔，維護最積極、支援網站最多（建議放第一）"),
    "exe-alt": ("yt-dlp.exe（備用用戶端）", "同上，但改用 TV / Safari / 行動版等 YouTube 用戶端，遇到「確認你不是機器人」或 403 時常有效"),
    "module": ("yt-dlp（內建模組）", "內建於程式的 yt-dlp Python 版，執行檔被防毒擋或損壞時使用"),
    "pytubefix": ("pytubefix", "完全獨立的 YouTube 下載程式庫（僅支援 YouTube），解簽章方式與 yt-dlp 不同"),
    "youtube-dl": ("youtube-dl", "yt-dlp 的前身（nightly 版）"),
    "direct": ("直接下載（嗅探結果）", "嗅探面板加入的媒體網址：帶著當時的 Referer / Cookie 直接下載，自動修正分段並驗證"),
    "sniff": ("通用網頁嗅探（內嵌瀏覽器）", "任何網頁：在背景以內嵌 WebView2 開啟、自動點播放並收集 m3u8 / mp4 / mpd，再挑最高畫質下載（最後手段）"),
}
DEFAULT_ORDER = ["site", "exe", "exe-alt", "module", "pytubefix", "youtube-dl", "sniff"]
YT_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")


def supports(engine: str, url: str) -> bool:
    """這個引擎能不能處理這個網址。"""
    from .sites import site_of
    host = (urlparse(url).hostname or "").lower()
    if site_of(url):                       # 有專屬規則的網站只用網站解析
        return engine == "site"
    if engine in ("site", "direct"):
        return False   # direct 只用於嗅探面板加入的項目
    if engine == "pytubefix":
        return any(host == h or host.endswith("." + h) for h in YT_HOSTS)
    return True
ENGINE_LABEL = {k: v[0] for k, v in ENGINES.items()}
ALT_CLIENTS = "youtube:player_client=tv_simply,web_safari,mweb,android_vr,tv"


def engine_order(settings: dict) -> list[str]:
    """設定中的順序（補上新加入的引擎、去掉不存在的）。"""
    saved = [e for e in settings.get("engine_order") or [] if e in ENGINES]
    for e in DEFAULT_ORDER:
        if e not in saved:
            idx = DEFAULT_ORDER.index(e)
            # 插在預設順序中前一個引擎的後面
            prev = [p for p in DEFAULT_ORDER[:idx] if p in saved]
            saved.insert(saved.index(prev[-1]) + 1 if prev else 0, e)
    return saved


def enabled_engines(settings: dict, url: str | None = None) -> list[str]:
    en = settings.get("engines") or {}
    return [e for e in engine_order(settings) if en.get(e, True) and (url is None or supports(e, url))]


INVALID_FN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str) -> str:
    n = INVALID_FN.sub("_", name).strip().rstrip(". ")
    return n[:180] or "untitled"


def build_args(opts: dict, url: str, playlist: bool, engine: str,
               name: str | None = None, files_out: str | None = None, media: dict | None = None,
               analyze: bool = False) -> list[str]:
    """產生各引擎的參數。name = 使用者自訂名稱；files_out = 記錄最終檔案路徑的檔案；media = 嗅探結果。"""
    if engine in ("pytubefix", "site", "sniff", "direct"):
        return ["--json", json.dumps({"opts": opts, "url": url, "playlist": playlist, "name": name,
                                      "files_out": files_out, "generic": engine == "sniff",
                                      "media": media if engine == "direct" else None, "analyze": analyze},
                                     ensure_ascii=False)]
    ydl = engine == "youtube-dl"
    out_dir = opts["out_dir"].rstrip("\\/")
    if name:
        n = safe_name(name)
        tpl = f"{n}/%(playlist_index)03d - %(title)s.%(ext)s" if playlist else f"{n}.%(ext)s"
    else:
        tpl = "%(playlist_title)s/%(playlist_index)03d - %(title)s.%(ext)s" if playlist else "%(title)s.%(ext)s"
    a = ["--newline", "--no-mtime", "--encoding", "utf-8", "-i",
         "--yes-playlist" if playlist else "--no-playlist"]
    if not ydl and files_out:
        a += ["--print-to-file", "after_move:filepath", files_out]
    if engine == "exe-alt":
        a += ["--extractor-args", ALT_CLIENTS]
    ff = core.find_file("ffmpeg.exe")
    if ff:
        a += ["--ffmpeg-location", str(ff.parent)]
    if ydl:
        a += ["-o", f"{out_dir}/{tpl}"]
    else:
        a += ["-P", out_dir, "-o", tpl]

    if opts["mode"] == "video":
        h = height_of(opts["v_quality"])
        if ydl:
            f = f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best" if h else "bestvideo+bestaudio/best"
        else:
            f = f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b" if h else "bv*+ba/b"
        a += ["-f", f, "--merge-output-format", opts["v_container"]]
        if not ydl:
            if opts.get("v_compat"):
                a += ["-S", "vcodec:h264,res,acodec:m4a"]
            a += ["--remux-video", opts["v_container"]]
    else:
        fmt = opts["a_format"]
        a += ["-f", "bestaudio/best" if ydl else "ba/b", "-x", "--audio-format", fmt,
              "--audio-quality", AUDIO_Q.get(opts["a_quality"], "0")]

    thumb_ok = not (opts["mode"] == "audio" and opts["a_format"] in ("wav", "best"))
    if ydl or (opts["mode"] == "video" and opts["v_container"] == "webm"):
        thumb_ok = False  # webm 不支援嵌入封面；youtube-dl 嵌入封面需額外的 AtomicParsley  # youtube-dl 嵌入 mp4 封面需 AtomicParsley，略過
    if opts.get("embed_thumb") and thumb_ok:
        a += ["--embed-thumbnail"]
    if opts.get("embed_meta"):
        a += ["--add-metadata" if ydl else "--embed-metadata"]
    sub_mode = opts.get("sub_mode") or ("embed" if opts.get("subs") else "none")
    if sub_mode != "none" and opts["mode"] == "video":
        langs = opts.get("sub_langs") or "en"
        a += ["--write-sub", "--sub-lang", langs] if ydl else ["--write-subs", "--sub-langs", langs]
        if sub_mode == "embed":
            a += ["--embed-subs"]
        elif sub_mode == "only":
            a += ["--skip-download"]
    if opts.get("rate_limit"):
        a += ["-r", f"{int(opts['rate_limit'])}K"]
    ck = opts.get("cookies")
    if ck and ck != "不使用" and not ydl:
        a += ["--cookies-from-browser", ck]
    return a + ["--", url]


def engine_cmd(engine: str) -> list[str] | None:
    if engine in ("exe", "exe-alt"):
        p = core.find_file("yt-dlp.exe")
        return [str(p)] if p else None
    if engine == "module":
        return core.self_cmd() + ["--engine", "yt-dlp"]
    if engine == "pytubefix":
        return core.self_cmd() + ["--engine", "pytubefix"]
    if engine in ("site", "sniff", "direct"):
        return core.self_cmd() + ["--engine", "site"]
    if engine == "youtube-dl":
        return core.self_cmd() + ["--engine", "youtube-dl"] if core.find_file("youtube-dl") else None
    return None


# ---------------------------------------------------------------- 內建 Python 引擎
class _PreferFinder:
    """讓 pylib 中「更新後」的模組優先於打包在 exe 內的版本。"""

    def __init__(self, mapping: dict[str, str]):
        self.mapping = mapping

    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top not in self.mapping:
            return None
        if "." not in name:
            return importlib.machinery.PathFinder.find_spec(name, [self.mapping[top]])
        return importlib.machinery.PathFinder.find_spec(name, path)


def _fix_stdio() -> None:
    for name, fd, h in (("stdout", 1, -11), ("stderr", 2, -12)):
        s = getattr(sys, name)
        if s is None:
            try:
                s = open(fd, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
            except OSError:
                import ctypes
                import msvcrt
                handle = ctypes.windll.kernel32.GetStdHandle(h)
                s = open(msvcrt.open_osfhandle(handle, 0), "w", encoding="utf-8", errors="replace", buffering=1)
            setattr(sys, name, s)
        else:
            try:
                s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:  # noqa: BLE001
                pass


def engine_main(argv: list[str]) -> None:
    _fix_stdio()
    import warnings
    warnings.filterwarnings("ignore", category=SyntaxWarning)  # youtube-dl 舊語法在新版 Python 的警告
    which, args = argv[0], argv[1:]
    if which == "yt-dlp":
        mapping = {}
        for mod, fname in (("yt_dlp", "yt_dlp.zip"), ("yt_dlp_ejs", "yt_dlp_ejs.zip")):
            p = core.PYLIB_DIR / fname
            if p.exists():
                mapping[mod] = str(p)
        if mapping:
            sys.meta_path.insert(0, _PreferFinder(mapping))
        import yt_dlp
        sys.argv = ["yt-dlp"] + args
        yt_dlp.main(args)
    elif which == "pytubefix":
        p = core.PYLIB_DIR / "pytubefix.zip"
        if p.exists():
            sys.meta_path.insert(0, _PreferFinder({"pytubefix": str(p)}))
        from . import ptf_engine
        sys.exit(ptf_engine.main(args))
    elif which == "site":
        p = core.PYLIB_DIR / "yt_dlp.zip"   # 網站引擎同樣優先使用更新後的 yt-dlp
        if p.exists():
            sys.meta_path.insert(0, _PreferFinder({"yt_dlp": str(p)}))
        from . import site_engine
        sys.exit(site_engine.main(args))
    elif which == "youtube-dl":
        zp = core.find_file("youtube-dl")
        if not zp:
            print("ERROR: 找不到 youtube-dl，請先到「工具與更新」更新", file=sys.stderr)
            sys.exit(2)
        sys.path.insert(0, str(zp))
        import youtube_dl
        sys.argv = ["youtube-dl"] + args
        youtube_dl.main(args)
    else:
        print(f"unknown engine {which}", file=sys.stderr)
        sys.exit(2)
