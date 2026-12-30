"""「網站解析」與「通用嗅探」引擎的子程序進入點。

  run.py --engine site --json <job>

輸出格式模仿 yt-dlp（[download] xx.x% …），讓 GUI 共用同一套進度解析。
標準輸入可接收指令：show（顯示驗證視窗）、ready（Javrate：播放器已就緒）。
"""
from __future__ import annotations

import contextlib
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
from .engine import AUDIO_Q, SUB_EXT, group_targets, height_of, safe_name

MEDIA_EXT = ('.mp4', '.mkv', '.webm', '.ts', '.mov', '.m4a', '.mp3', '.opus', '.flac', '.wav', '.aac', '.ogg', '.weba')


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


def _format_opts(opts: dict) -> dict:
    """yt-dlp 的格式選擇設定；下載與續傳辨識共用，兩邊才會選到同一個來源。"""
    h = height_of(opts.get("v_quality"))
    if opts.get("mode") == "audio":
        fmt = "ba/b"
    elif h:
        fmt = f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"
    else:
        fmt = "bestvideo*+bestaudio/best"
    return {"format": fmt, "format_sort": ["res", "br"]}


def _media_id(media: dict, info: dict, opts: dict) -> str:
    """直接嗅探的媒體是哪一部：網址可能只差 token 卻是不同影片，因此也看頁面標題與解析後的實際來源
    （只看會下載的來源；其他畫質換了伺服器不影響續傳）。"""
    import copy

    import yt_dlp

    from .sites import media_key
    title = media.get("page_title") or media.get("title") or ""   # page_title 不含多選時加上的畫質後綴
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, **_format_opts(opts)}) as ydl:
            picked = ydl.process_ie_result(copy.deepcopy(info), download=False)
        sources = picked.get("requested_formats") or [picked]
    except yt_dlp.utils.YoutubeDLError:   # 選不出格式時由下載步驟回報原因
        sources = info.get("formats") or [info]
    parts = [media_key(media["url"]), title, *sorted(media_key(f["url"]) for f in sources if f.get("url"))]
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()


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
        info = resolve(capture, cancel, _out, subtitle_only=(sub_mode == "only" and not job.get("analyze")),
                       audio_ok=opts.get("mode") == "audio" or bool(media))
        if media and opts.get("mode") != "audio" and sub_mode != "only" and (
                media.get("kind") == "音訊" or all(f.get("vcodec") == "none" for f in info.get("formats") or [info])):
            opts = dict(opts, mode="audio", a_format="best")   # 沒有影像可封裝成影片
            _out("[site] 這是純音訊，將保留原始音訊格式。")
        if job.get("analyze"):   # 只分析：列出畫質、字幕後結束，不下載
            fmts = [f for f in (info.get("formats") or [info]) if f.get("vcodec") != "none"]
            heights = sorted({f["height"] for f in fmts if f.get("height")}, reverse=True)
            subs = {lang: len(t) for lang, t in (info.get("subtitles") or {}).items()}
            _out("[analysis] " + json.dumps({"title": clean_title(info.get("title") or ""), "heights": heights,
                                             "subtitles": subs, "duration": info.get("duration")}, ensure_ascii=False))
            return 0
        # 同一頁可能有多個同名媒體，必須以媒體網址區分（忽略會過期的 token，重新嗅探後仍能續傳）。
        # 續傳鍵會寫進輸出資料夾的 job.json，媒體網址可能含授權參數，因此只留雜湊
        resume_key = f"{media.get('page_url')}|{_media_id(media, info, opts)}|{media.get('kind')}" if media else url
        # 直接嗅探的標題會隨選取方式改變（多選時加上畫質），暫存檔改用固定名稱才能接續
        files = _download(info, capture, rule, opts, resume_key, name, cancel, tmp_name="media" if media else None)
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


@contextlib.contextmanager
def _claim_workdir(parent: Path, key: str):
    """取得一個只有本程序使用的工作資料夾；同一鍵已有別的程序在用時改用「鍵-2」。

    以作業系統的檔案鎖判斷，程序被強制結束時會自動解除，不影響下次續傳。"""
    import msvcrt
    jobs = [parent / (key if i == 1 else f"{key}-{i}") for i in range(1, 100)]
    jobs.sort(key=lambda d: not (d / "job.json").exists())   # 優先接續未完成的（可能留在「鍵-2」）
    for job in jobs:
        lock = parent / f"{job.name}.lock"
        for _ in range(20):
            parent.mkdir(parents=True, exist_ok=True)
            try:
                f = open(lock, "a+b")
                break
            except FileNotFoundError:   # 另一個工作剛好把空的上層資料夾刪掉
                continue
            except OSError:
                f = None
                break
        else:
            f = None
        if f is None:
            continue
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            f.close()
            continue
        break
    else:
        raise RuntimeError("無法建立下載工作資料夾。")
    try:
        yield job
    finally:
        f.close()   # 關閉即解除鎖定
        with contextlib.suppress(OSError):
            lock.unlink()
        with contextlib.suppress(OSError):
            parent.rmdir()   # 空了就刪掉


def _download(info, capture, rule, opts, url, name, cancel, tmp_name=None) -> list[Path]:
    out_dir = Path(opts["out_dir"]).resolve()
    # 續傳用的工作資料夾：同網址 + 同設定 → 同一個資料夾
    key = (f"{url}|{opts['mode']}|{site_sub_mode(opts)}|{opts.get('v_quality')}|{opts.get('a_format')}"
           f"|{opts.get('v_container')}")
    with _claim_workdir(out_dir / ".univdl-parts", hashlib.sha1(key.encode()).hexdigest()[:12]) as job:
        return _download_in(job, out_dir, info, capture, rule, opts, url, name, cancel, tmp_name)


def _download_in(job: Path, out_dir: Path, info, capture, rule, opts, url, name, cancel, tmp_name=None) -> list[Path]:
    from .sites.browser import Logger, SessionYDL, check_cancel, set_cookies
    from .sites.media_repair import normalize_partial, verify_video

    ffmpeg = core.find_file("ffmpeg.exe")
    if not ffmpeg:
        raise RuntimeError("找不到 ffmpeg")
    audio = opts["mode"] == "audio"
    sub_mode = site_sub_mode(opts)
    want_subs = sub_mode in ("embed", "separate", "only") and not audio
    if sub_mode == "only" and not info.get("subtitles"):
        raise RuntimeError("沒有可獨立下載的字幕（可能是燒錄在畫面上）。")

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
        **_format_opts(opts), "ffmpeg_location": str(ffmpeg.parent),
        "outtmpl": str(job / f"{tmp_name or '%(title).100B [%(id).60B]'}.%(ext)s"), "windowsfilenames": True,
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
        if not media:   # 只有字幕：檔名是「片名.語言.vtt」，語言要保留在後綴裡
            stem = stem.rsplit(".", 1)[0]
        base = safe_name(name) if name else safe_name(clean_title(info.get("title") or stem.rsplit(" [", 1)[0]))
        moved = _move_group(sorted(produced, key=lambda x: x != main_file), stem, out_dir, base)
        meta["completed"] = True
        shutil.rmtree(job, ignore_errors=True)
        for m in moved:
            _out(f"[site] 已儲存：{m}")
        return moved
    except Exception:
        _out(f"[site] 未完成的檔案保留在 {job}，下次以相同設定重新下載會接續。")
        raise


def _move_group(files: list[Path], stem: str, out_dir: Path, base: str) -> list[Path]:
    """把影片與字幕以同一個名稱移到輸出資料夾。

    工作資料夾與輸出在同一磁碟，Windows 的 rename 遇到同名會失敗而不是覆寫，
    因此兩個工作同時完成同名檔案時也不會互相蓋掉。"""
    while True:
        targets = group_targets(files, stem, base, out_dir)
        done: list[tuple[Path, Path]] = []
        try:
            for src, dst in zip(files, targets):
                os.rename(src, dst)
                done.append((src, dst))
            return targets
        except OSError as e:
            for src, dst in reversed(done):   # 整組退回，避免影片與字幕編號不一致
                os.rename(dst, src)
            if not isinstance(e, FileExistsError):
                raise
