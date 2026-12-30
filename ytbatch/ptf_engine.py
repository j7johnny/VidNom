"""pytubefix 引擎轉接層：輸出格式模仿 yt-dlp（[download] xx.x% …），讓 GUI 共用同一套進度解析。

pytubefix 解 YouTube 簽章需要 Node.js；這裡改用程式已內附的 Deno（以 Node 相容模式執行），
不需要另外安裝 Node。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

from . import core
from .engine import AUDIO_Q, height_of, safe_name

os.environ.setdefault("AIOHTTP_NO_EXTENSIONS", "1")


def _out(msg: str) -> None:
    print(msg, flush=True)


def _install_deno_shim() -> None:
    deno = core.find_file("deno.exe")
    fake = types.ModuleType("nodejs_wheel")
    fake_exe = types.ModuleType("nodejs_wheel.executable")
    fake_exe.ROOT_DIR = str(deno.parent) if deno else ""
    fake.executable = fake_exe
    sys.modules.setdefault("nodejs_wheel", fake)
    sys.modules.setdefault("nodejs_wheel.executable", fake_exe)
    try:
        from pytubefix.sig_nsig import node_runner as nr
    except ImportError:
        return
    if not deno:
        return

    def _start(self):
        self.proc = subprocess.Popen(
            [str(deno), "run", "-A", "--unstable-detect-cjs", nr.RUNNER_PATH],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            encoding="utf-8", errors="replace", bufsize=1, creationflags=core.CREATE_NO_WINDOW)
    nr.NodeRunner._start_process = _start


def _fmt_size(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024:
            return f"{n:.2f}{unit}"
        n /= 1024
    return f"{n:.2f}TiB"


class _Progress:
    """把多個串流的下載進度合併成一條 [download] 進度。"""

    def __init__(self, total: int):
        self.total = max(total, 1)
        self.base = 0
        self.t0 = time.time()
        self.last = 0.0

    def cb(self, stream, chunk, remaining):
        done = self.base + (stream.filesize - remaining)
        now = time.time()
        if now - self.last < 0.3 and remaining:
            return
        self.last = now
        el = max(now - self.t0, 0.01)
        speed = done / el
        eta = (self.total - done) / speed if speed else 0
        _out(f"[download] {done / self.total * 100:5.1f}% of {_fmt_size(self.total)} at {_fmt_size(speed)}/s "
             f"ETA {int(eta // 60):02d}:{int(eta % 60):02d}")

    def finish_stream(self, stream):
        self.base += stream.filesize


def _ffmpeg() -> str:
    p = core.find_file("ffmpeg.exe")
    if not p:
        raise RuntimeError("找不到 ffmpeg")
    return str(p)


def _run_ffmpeg(args: list[str]) -> None:
    p = subprocess.run([_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y"] + args,
                       capture_output=True, creationflags=core.CREATE_NO_WINDOW)
    if p.returncode:
        raise RuntimeError("ffmpeg: " + p.stderr.decode("utf-8", "replace").strip()[-400:])


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        c = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not c.exists():
            return c
        i += 1


def _pick_video(yt, opts):
    h = height_of(opts["v_quality"]) or 99999
    cont = opts["v_container"]
    vids = [s for s in yt.streams.filter(adaptive=True, only_video=True) if s.resolution]
    vids = [s for s in vids if int(s.resolution.rstrip("p")) <= h] or vids
    if opts.get("v_compat"):
        vids = [s for s in vids if "avc1" in (s.video_codec or "")] or vids

    def key(s):
        res = int(s.resolution.rstrip("p"))
        pref = (cont == "webm" and s.subtype == "webm") or (cont == "mp4" and s.subtype == "mp4")
        return (res, s.fps or 0, pref, s.bitrate or 0)
    v = max(vids, key=key) if vids else None
    auds = list(yt.streams.filter(only_audio=True))
    want = "mp4" if (cont == "mp4" and (opts.get("v_compat") or v is None or v.subtype == "mp4")) else "webm"
    a = max(auds, key=lambda s: ((s.subtype == want), s.abr and int(s.abr.rstrip("kbps")) or 0)) if auds else None
    return v, a


def _download_one(yt, opts, out_dir: Path, name: str | None) -> Path:
    title = yt.title
    stem = safe_name(name or title)
    meta = ["-metadata", f"title={title}", "-metadata", f"artist={yt.author}"] if opts.get("embed_meta") else []
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".ytb-") as td:
        td = Path(td)
        if opts["mode"] == "video":
            v, a = _pick_video(yt, opts)
            if not v:  # 沒有分離串流 → 用合併串流
                prog = yt.streams.filter(progressive=True).get_highest_resolution()
                v, a = prog, None
            streams = [s for s in (v, a) if s]
            final = _unique(out_dir / f"{stem}.{opts['v_container']}")
            _out(f"[download] Destination: {final}")
            pr = _Progress(sum(s.filesize for s in streams))
            yt.register_on_progress_callback(pr.cb)
            files = []
            for i, s in enumerate(streams):
                files.append(Path(s.download(output_path=str(td), filename=f"s{i}.{s.subtype}")))
                pr.finish_stream(s)
            _out(f"[Merger] Merging formats into \"{final}\"")
            inputs = sum((["-i", str(f)] for f in files), [])
            extra = ["-movflags", "+faststart"] if final.suffix == ".mp4" else []
            _run_ffmpeg(inputs + ["-map", "0:v:0"] + (["-map", "1:a:0"] if len(files) > 1 else ["-map", "0:a?"])
                        + ["-c", "copy"] + meta + extra + [str(final)])
        else:
            auds = list(yt.streams.filter(only_audio=True))
            if not auds:
                raise RuntimeError("沒有可用的音訊串流")
            a = max(auds, key=lambda s: s.abr and int(s.abr.rstrip("kbps")) or 0)
            fmt = opts["a_format"]
            src_codec = "opus" if "opus" in (a.audio_codec or "") else "aac"
            ext = {"best": "opus" if src_codec == "opus" else "m4a"}.get(fmt, fmt)
            final = _unique(out_dir / f"{stem}.{ext}")
            _out(f"[download] Destination: {final}")
            pr = _Progress(a.filesize)
            yt.register_on_progress_callback(pr.cb)
            src = Path(a.download(output_path=str(td), filename=f"a.{a.subtype}"))
            q = AUDIO_Q.get(opts["a_quality"], "0")
            br = None if q == "0" else q.replace("K", "k")
            _out(f"[ExtractAudio] Destination: {final}")
            if fmt == "best" or (fmt == "opus" and src_codec == "opus") or (fmt == "m4a" and src_codec == "aac"):
                codec = ["-c:a", "copy"]
            elif fmt == "mp3":
                codec = ["-c:a", "libmp3lame"] + (["-b:a", br] if br else ["-q:a", "0"])
            elif fmt == "m4a":
                codec = ["-c:a", "aac", "-b:a", br or "256k"]
            elif fmt == "opus":
                codec = ["-c:a", "libopus", "-b:a", br or "192k"]
            elif fmt == "flac":
                codec = ["-c:a", "flac"]
            else:  # wav
                codec = ["-c:a", "pcm_s16le"]
            _run_ffmpeg(["-i", str(src), "-vn"] + codec + meta + [str(final)])
    _out(f"[download] 100.0% of {_fmt_size(final.stat().st_size)} at 0B/s ETA 00:00")
    return final


def main(argv: list[str]) -> int:
    _install_deno_shim()
    if argv and argv[0] == "--version":
        import pytubefix
        from pytubefix import Channel, Playlist, YouTube  # noqa: F401  確認下載時需要的部分也能載入
        print(getattr(pytubefix, "__version__", None) or _pkg_version())
        return 0
    if len(argv) < 2 or argv[0] != "--json":
        print("usage: --json <job>", file=sys.stderr)
        return 2
    job = json.loads(argv[1])
    opts, url, name = job["opts"], job["url"], job.get("name")
    from pytubefix import Channel, Playlist, YouTube

    out_dir = Path(opts["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    failed = 0
    if job["playlist"]:
        coll = Channel(url) if "/@" in url or "/channel/" in url or "/c/" in url or "/user/" in url else Playlist(url)
        folder = out_dir / safe_name(name or getattr(coll, "title", None) or "playlist")
        folder.mkdir(parents=True, exist_ok=True)
        videos = list(coll.videos)
        _out(f"[youtube:tab] Playlist {folder.name}: Downloading {len(videos)} items")
        for i, yt in enumerate(videos, 1):
            _out(f"[download] Downloading item {i} of {len(videos)}")
            try:
                files.append(_download_one(yt, opts, folder, f"{i:03d} - {yt.title}"))
            except Exception as e:  # noqa: BLE001
                failed += 1
                _out(f"ERROR: [{i}] {e}")
    else:
        try:
            files.append(_download_one(YouTube(url), opts, out_dir, name))
        except Exception as e:  # noqa: BLE001
            _out(f"ERROR: {e}")
            failed += 1
    if job.get("files_out"):
        Path(job["files_out"]).write_text("\n".join(str(f) for f in files), encoding="utf-8")
    return 1 if failed else 0


def _pkg_version() -> str:
    try:
        from importlib.metadata import version
        return version("pytubefix")
    except Exception:  # noqa: BLE001
        return "?"
