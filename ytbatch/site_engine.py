"""「網站解析」與「通用嗅探」引擎的子程序進入點。

  run.py --engine site --json <job>

輸出格式模仿 yt-dlp（[download] xx.x% …），讓 GUI 共用同一套進度解析。
標準輸入可接收指令：show（顯示驗證視窗）、ready（Javrate：播放器已就緒）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

from . import core
from .engine import AUDIO_Q, height_of, safe_name

MEDIA_EXT = ('.mp4', '.mkv', '.webm', '.ts', '.mov', '.m4a', '.mp3', '.opus', '.flac', '.wav', '.aac', '.ogg')
SUB_EXT = ('.vtt', '.srt', '.ass', '.ttml')


def _out(msg: str) -> None:
    print(msg, flush=True)


def _fmt_size(n) -> str:
    if not n:
        return "?"
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024:
            return f"{n:.2f}{unit}"
        n /= 1024
    return f"{n:.2f}TiB"


def _fmt_eta(s) -> str:
    if s is None:
        return "--:--"
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def _stdin_reader(ready, show):
    try:
        for line in sys.stdin:
            cmd = line.strip().lower()
            if cmd == "show":
                show.set()
            elif cmd == "ready":
                ready.set()
    except Exception:  # noqa: BLE001
        pass


def site_sub_mode(opts: dict) -> str:
    """網站解析的字幕保存方式（與 javrate下載器 相同的四種）：separate / embed / none / only。"""
    if opts.get("mode") == "audio":
        return "none"
    m = opts.get("site_sub_mode") or "separate"
    return m if m in ("separate", "embed", "none", "only") else "separate"


def clean_title(title: str) -> str:
    """去掉網頁標題中的網站名稱等尾巴。"""
    from .sites import SITE_HOSTS, SITE_LABEL
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731  「JAV HD Porn」≈「JavHDPorn」
    words = {norm(w) for w in SITE_LABEL.values()} | {norm(h.split(".")[-2]) for h in SITE_HOSTS if "." in h}
    parts = [p for p in re.split(r"\s+[-|｜–—]\s+", title or "") if p.strip()]
    keep = [p for p in parts if not any(w and w in norm(p) for w in words)] or parts
    return " - ".join(keep).strip() or "video"


def main(argv: list[str]) -> int:
    if argv and argv[0] == "--version":
        import yt_dlp
        from .sites.backend import preferred
        print(f"yt-dlp {yt_dlp.version.__version__} / browser {preferred()}")
        return 0
    if len(argv) < 2 or argv[0] != "--json":
        print("usage: --json <job>", file=sys.stderr)
        return 2
    job = json.loads(argv[1])
    from .sites import rule_for
    from .sites.browser import Cancelled, Capture, capture_page, resolve

    opts, url, name, files_out = job["opts"], job["url"], job.get("name"), job.get("files_out")
    rule = rule_for(url)
    if job.get("generic"):
        rule = rule_for(None)
    cancel, ready, show = threading.Event(), threading.Event(), threading.Event()
    threading.Thread(target=_stdin_reader, args=(ready, show), daemon=True).start()
    if not job.get("media"):
        _out(f"[site] 解析方式：{rule['label']}（{'下載期間持續轉送授權' if rule['strategy'] == 'token-session' else '解析後關閉瀏覽器'}）")
    capture = None
    media = job.get("media")
    try:
        if media:   # 嗅探面板加入的媒體：不需再開瀏覽器
            rule = dict(rule_for(None), png_prefixed_ts=True)
            hdr = {k.title(): v for k, v in (media.get("headers") or {}).items()}
            hdr.setdefault("Referer", media.get("page_url") or url)
            capture = Capture(media.get("title") or "video", {media["url"]: hdr}, media.get("subtitles") or {},
                              {"User-Agent": hdr.get("User-Agent", "Mozilla/5.0"), "Referer": hdr["Referer"]},
                              media.get("cookies") or [])
            _out(f"[site] 直接下載嗅探到的{media.get('kind', '媒體')}（來源頁：{media.get('page_url', '')}）")
        elif rule["strategy"] == "token-session":
            capture = capture_page(url, ready, cancel, _out, show)
        else:
            from .sites.sniff import capture_sniff
            capture = capture_sniff(url, rule, ready, cancel, _out, show)
        sub_mode = site_sub_mode(opts)
        info = resolve(capture, cancel, _out, subtitle_only=(sub_mode == "only" and not job.get("analyze")))
        if job.get("analyze"):   # 只分析：列出畫質、字幕後結束，不下載
            fmts = [f for f in (info.get("formats") or [info]) if f.get("vcodec") != "none"]
            heights = sorted({f["height"] for f in fmts if f.get("height")}, reverse=True)
            subs = {lang: len(t) for lang, t in (info.get("subtitles") or {}).items()}
            _out("[analysis] " + json.dumps({"title": clean_title(info.get("title") or ""), "heights": heights,
                                             "subtitles": subs, "duration": info.get("duration")}, ensure_ascii=False))
            return 0
        resume_key = f"{media.get('page_url')}|{media.get('title')}|{media.get('kind')}" if media else url
        files = _download(info, capture, rule, opts, resume_key, name, cancel)
        if files_out:
            Path(files_out).write_text("\n".join(str(f) for f in files), encoding="utf-8")
        return 0
    except Cancelled:
        _out("ERROR: 已取消")
        return 130
    except Exception as e:  # noqa: BLE001
        import traceback
        first = (str(e).strip().splitlines() or [type(e).__name__])[0]
        _out(f"ERROR: {first}")
        for line in traceback.format_exc().splitlines():
            _out(f"[debug] {line}")
        return 1
    finally:
        if capture is not None and capture.session:
            capture.session.close()


def _download(info, capture, rule, opts, url, name, cancel) -> list[Path]:
    from .sites.browser import Logger, SessionYDL, check_cancel, set_cookies
    from .sites.media_repair import normalize_partial, verify_video

    ffmpeg = core.find_file("ffmpeg.exe")
    if not ffmpeg:
        raise RuntimeError("找不到 ffmpeg")
    out_dir = Path(opts["out_dir"]).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    audio = opts["mode"] == "audio"
    sub_mode = site_sub_mode(opts)
    want_subs = sub_mode in ("embed", "separate", "only") and not audio
    if sub_mode == "only" and not info.get("subtitles"):
        raise RuntimeError("沒有可獨立下載的字幕（可能是燒錄在畫面上）。")

    # 續傳用的工作資料夾：同網址 + 同設定 → 同一個資料夾
    key = f"{url}|{opts['mode']}|{sub_mode}|{opts.get('v_quality')}|{opts.get('a_format')}|{opts.get('v_container')}"
    job = out_dir / ".univdl-parts" / hashlib.sha1(key.encode()).hexdigest()[:12]
    meta_file = job / "job.json"
    if meta_file.exists():
        _out("[site] 找到同一網址與設定的未完成下載，將從中斷處接續。")
    job.mkdir(parents=True, exist_ok=True)
    meta = {"page_url": url, "completed": False, "started": time.time()}
    meta_file.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    png_fix = bool(rule.get("png_prefixed_ts")) and sub_mode != "only"
    if png_fix:
        for partial in job.glob("*.part"):
            migrated = normalize_partial(partial)
            if migrated:
                _out(f"[site] 已修正舊的未完成分段（{migrated['prefixes_removed']} 段圖片前綴）。")
        _out("[site] 已啟用分段圖片前綴修正。")

    last = [0.0]

    def hook(d):
        check_cancel(cancel)
        if d["status"] == "downloading":
            now = time.monotonic()
            if now - last[0] < 0.3:
                return
            last[0] = now
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes", 0)
            fi, fc = d.get("fragment_index"), d.get("fragment_count")
            pct = done / total * 100 if total else (fi / fc * 100 if fi and fc else 0)
            frag = f" (frag {fi}/{fc})" if fi and fc else ""
            _out(f"[download] {min(pct, 100):5.1f}% of ~{_fmt_size(total)} at {_fmt_size(d.get('speed'))}/s "
                 f"ETA {_fmt_eta(d.get('eta'))}{frag}")
        elif d["status"] == "finished":
            _out("[Merger] 檔案下載完成，正在封裝…")

    container = opts.get("v_container", "mp4")
    if container == "webm":
        container = "mkv"   # 這類來源多為 H.264，webm 無法封裝
    if sub_mode == "embed" and info.get("subtitles"):
        container = "mkv"   # 與原版相同：MKV 內含可切換字幕軌，影片不重新壓縮
    h = height_of(opts.get("v_quality"))
    if audio:
        fmt = "ba/b"
    elif h:
        fmt = f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"
    else:
        fmt = "bestvideo*+bestaudio/best"
    pps = []
    if audio:
        q = AUDIO_Q.get(opts.get("a_quality"), "0")
        pps.append({"key": "FFmpegExtractAudio", "preferredcodec": opts.get("a_format", "mp3"),
                    "preferredquality": q.rstrip("K") if q != "0" else "0"})
    else:
        pps.append({"key": "FFmpegVideoRemuxer", "preferedformat": container})
        if sub_mode == "embed":
            pps.append({"key": "FFmpegEmbedSubtitle", "already_have_subtitle": False})
    ydl_opts = {
        "format": fmt, "format_sort": ["res", "br"], "ffmpeg_location": str(ffmpeg.parent),
        "outtmpl": str(job / "%(title).100B [%(id).60B].%(ext)s"), "windowsfilenames": True,
        "noplaylist": True, "logger": Logger(_out), "http_headers": capture.headers,
        "socket_timeout": 30, "retries": 5, "fragment_retries": 5, "continuedl": True,
        "progress_hooks": [hook], "skip_unavailable_fragments": False, "normalize_png_hls": png_fix,
        "hls_prefer_native": True, "writesubtitles": want_subs or sub_mode == "only",
        "subtitleslangs": ["all"], "subtitlesformat": "srt/vtt/ass/ttml/best",
        "skip_download": sub_mode == "only", "merge_output_format": container, "postprocessors": pps,
        "test": os.environ.get("UNIVDL_SITE_TEST") == "1",
    }
    if opts.get("rate_limit"):
        ydl_opts["ratelimit"] = int(opts["rate_limit"]) * 1024
    if want_subs and not info.get("subtitles"):
        _out("[site] 此影片沒有獨立字幕，只保存影片。")
    _out(f"[download] Destination: {clean_title(info.get('title'))}")
    try:
        with SessionYDL(ydl_opts, capture.session) as ydl:
            set_cookies(ydl, capture.cookies)
            ydl.process_ie_result(dict(info), download=True)
        check_cancel(cancel)
        produced = [p for p in job.iterdir() if p.is_file() and p.suffix.lower() in MEDIA_EXT + SUB_EXT]
        media = [p for p in produced if p.suffix.lower() in MEDIA_EXT]
        if sub_mode != "only" and not media:
            raise RuntimeError("沒有產生完成的影片檔案，未標記為完成。")
        if not produced:
            raise RuntimeError("沒有產生任何檔案。")
        if not audio:
            for v in [p for p in media if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".ts", ".mov")]:
                _out("[site] 正在檢查影片串流與實際解碼…")
                r = verify_video(v, str(ffmpeg), seek_samples=True)
                _out(f"[site] 影片驗證通過：{r['codec']}，{r['width']}×{r['height']}"
                     f"{'，含音軌' if r['audio'] else '，無音軌'}")
        # 移到輸出資料夾，以自訂名稱或清理過的標題命名
        main_file = (media or produced)[0]
        stem = main_file.stem
        base = safe_name(name) if name else safe_name(clean_title(info.get("title") or stem.rsplit(" [", 1)[0]))
        moved = []
        for p in sorted(produced, key=lambda x: x != main_file):
            rest = p.name[len(stem):] if p.name.startswith(stem) else p.suffix
            dst = _unique(out_dir / f"{base}{rest}")
            shutil.move(str(p), dst)
            moved.append(dst)
        meta["completed"] = True
        shutil.rmtree(job, ignore_errors=True)
        try:
            (out_dir / ".univdl-parts").rmdir()   # 空了就刪掉
        except OSError:
            pass
        for m in moved:
            _out(f"[site] 已儲存：{m}")
        return moved
    except Exception:
        _out(f"[site] 未完成的檔案保留在 {job}，下次以相同設定重新下載會接續。")
        raise


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        c = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not c.exists():
            return c
        i += 1
