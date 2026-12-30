"""路徑、工具定位、多重下載方式、元件更新器。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
import zipimport
from pathlib import Path

APP_NAME = "UniVDL"
APP_TITLE = "萬用影片下載器"
APP_VERSION = "2.3.0"

FROZEN = getattr(sys, "frozen", False)
DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP_NAME
BIN_DIR = DATA_DIR / "bin"          # 使用者可寫入、可更新的工具目錄
PYLIB_DIR = DATA_DIR / "pylib"      # 更新後的 yt-dlp Python 模組
SETTINGS_FILE = DATA_DIR / "settings.json"
QUEUE_FILE = DATA_DIR / "queue.json"
LOG_DIR = DATA_DIR / "logs"
TMP_DIR = DATA_DIR / "tmp"

# 安裝後的結構（全部使用官方簽章的 python.org 執行環境，沒有自製 exe，
# 因此不會被 Windows「智慧型應用程式控制」擋下）：
#   <安裝目錄>\python\pythonw.exe   官方 embeddable Python + tkinter
#   <安裝目錄>\app\run.py, ytbatch\   本程式原始碼（APP_DIR）
#   <安裝目錄>\lib\                  yt-dlp 等純 Python 套件
#   <安裝目錄>\bin\                  內附工具初始版本（SEED_BIN）
if FROZEN:  # 舊的 PyInstaller 打包方式（保留相容）
    APP_DIR = Path(sys.executable).resolve().parent
    SEED_BIN = APP_DIR / "bin"
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    _installed_bin = APP_DIR.parent / "bin"
    SEED_BIN = Path(os.environ.get("YTB_SEED_BIN") or
                    (_installed_bin if (APP_DIR.parent / "python").is_dir() else APP_DIR / "vendor" / "bin"))

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
UA = f"Mozilla/5.0 ({APP_NAME}/{APP_VERSION})"

for _d in (BIN_DIR, PYLIB_DIR, LOG_DIR, TMP_DIR):
    _d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 工具定位
def self_cmd() -> list[str]:
    """呼叫本程式自己（用於內建 Python 引擎）。"""
    if FROZEN:
        return [sys.executable]
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"   # 主控台版較適合擷取輸出（視窗已以 CREATE_NO_WINDOW 隱藏）
    return [str(exe), str(APP_DIR / "run.py")]


def find_file(name: str) -> Path | None:
    """依序找：使用者 bin → 安裝附帶 bin → 系統 PATH。"""
    for d in (BIN_DIR, SEED_BIN):
        p = d / name
        if p.is_file():
            return p
    w = shutil.which(name)
    return Path(w) if w else None


def seed_tools(log=print) -> None:
    """把安裝檔附帶的工具複製到使用者 bin（若較新或不存在）。"""
    if not SEED_BIN.is_dir() or SEED_BIN.resolve() == BIN_DIR.resolve():
        return
    for src in SEED_BIN.iterdir():
        if not src.is_file():
            continue
        dst = BIN_DIR / src.name
        try:
            if not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime + 1:
                shutil.copy2(src, dst)
                log(f"[初始化] 已部署 {src.name}")
        except OSError as e:
            log(f"[初始化] 無法複製 {src.name}: {e}")


def tool_env() -> dict:
    """子程序環境：把工具目錄放進 PATH（讓 yt-dlp 找到 deno / ffmpeg）。"""
    env = os.environ.copy()
    extra = [str(BIN_DIR)]
    if SEED_BIN.is_dir():
        extra.append(str(SEED_BIN))
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def run_capture(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd, capture_output=True, timeout=timeout, env=tool_env(),
            creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
        )
        out = (p.stdout + p.stderr).decode("utf-8", errors="replace")
        return p.returncode, out
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=CREATE_NO_WINDOW)
    else:
        proc.kill()


# ---------------------------------------------------------------- 下載（三重備援）
def _ssl_contexts():
    yield ssl.create_default_context()
    try:
        import certifi
        yield ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        pass


def _dl_urllib(url: str, dest: Path, progress=None) -> None:
    last_err = None
    for ctx in _ssl_contexts():
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, context=ctx, timeout=60) as r, open(dest, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(done / total * 100)
            if total and done != total:   # 連線中途斷掉時 read() 只會正常結束，不會丟出例外
                raise RuntimeError(f"下載不完整（{done} / {total} bytes）")
            return
        except ssl.SSLError as e:
            last_err = e
        except urllib.error.URLError as e:   # urlopen 會把憑證錯誤包成 URLError
            if not isinstance(e.reason, ssl.SSLError):
                raise
            last_err = e
    raise last_err or RuntimeError("SSL 失敗")


def _dl_curl(url: str, dest: Path, progress=None) -> None:
    curl = shutil.which("curl") or r"C:\Windows\System32\curl.exe"
    p = subprocess.run([curl, "-L", "--fail", "-sS", "-A", UA, "-o", str(dest), url],
                       capture_output=True, creationflags=CREATE_NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode(errors="replace").strip() or f"curl exit {p.returncode}")


def _dl_powershell(url: str, dest: Path, progress=None) -> None:
    ps = (f"$ProgressPreference='SilentlyContinue';"
          f"[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;"
          f"Invoke-WebRequest -UseBasicParsing -Uri '{url}' -OutFile '{dest}'")
    p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       capture_output=True, creationflags=CREATE_NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode(errors="replace").strip()[:300])


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, log=print, progress=None, sha256: str | None = None) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    errors = []
    for name, fn in (("urllib", _dl_urllib), ("curl", _dl_curl), ("PowerShell", _dl_powershell)):
        try:
            if tmp.exists():
                tmp.unlink()
            fn(url, tmp, progress)
            if tmp.stat().st_size == 0:
                raise RuntimeError("檔案大小為 0")
            if sha256 and _sha256(tmp) != sha256.lower():
                raise RuntimeError("檔案雜湊不符（下載不完整或遭竄改）")
            os.replace(tmp, dest)
            return dest
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            log(f"  ↳ 以 {name} 下載失敗，改用下一種方式… ({e})")
    raise RuntimeError("所有下載方式都失敗：\n" + "\n".join(errors))


def fetch_json(url: str, log=print) -> dict:
    with tempfile.TemporaryDirectory() as td:
        p = download(url, Path(td) / "data.json", log=log)
        return json.loads(p.read_text(encoding="utf-8"))


def _extract_from_zip(zip_path: Path, names: list[str], dest_dir: Path) -> list[str]:
    got = []
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            base = info.filename.rsplit("/", 1)[-1]
            if base in names and base not in got:
                tmp = dest_dir / (base + ".new")
                with z.open(info) as src, open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(tmp, dest_dir / base)
                got.append(base)
    return got


def _zip_problem(zip_path: Path, package: str) -> str | None:
    """更新後的 Python 模組 zip 是否可用；有問題時回傳原因。

    zip 損壞時 Python 會改用內建模組，光看 --version 成功無法發現。"""
    try:
        with zipfile.ZipFile(zip_path) as z:
            if f"{package}/__init__.py" not in z.namelist():
                return f"{zip_path.name} 內沒有 {package} 套件"
            if bad := z.testzip():
                return f"{zip_path.name} 內的 {bad} 已損壞"
        loader = zipimport.zipimporter(str(zip_path))
        loader.invalidate_caches()   # 同一路徑剛被更新過，不能用舊的目錄快取
        loader.get_code(package)     # 確認 Python 真的能從這個 zip 載入，而不是退回內建版
        return None
    except Exception as e:  # noqa: BLE001
        return f"{zip_path.name} 無法讀取（{e}）"


def _module_problem(*mods: tuple[str, str]) -> str | None:
    for fname, package in mods:
        p = PYLIB_DIR / fname
        if p.exists() and (why := _zip_problem(p, package)):
            return why
    return None


# ---------------------------------------------------------------- 版本查詢
def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def ver_ytdlp_exe() -> str | None:
    p = find_file("yt-dlp.exe")
    if not p:
        return None
    rc, out = run_capture([str(p), "--version"])
    return _first_line(out) if rc == 0 else f"錯誤: {_first_line(out)}"


def ver_ytdlp_module() -> str | None:
    if why := _module_problem(("yt_dlp.zip", "yt_dlp"), ("yt_dlp_ejs.zip", "yt_dlp_ejs")):
        return f"錯誤: 更新檔損壞，目前使用內建版：{why}"
    rc, out = run_capture(self_cmd() + ["--engine", "yt-dlp", "--version"])
    src = "已更新版" if (PYLIB_DIR / "yt_dlp.zip").exists() else "內建版"
    return f"{_first_line(out)} ({src})" if rc == 0 else f"錯誤: {_first_line(out)}"


def ver_youtube_dl() -> str | None:
    if not find_file("youtube-dl"):
        return None
    rc, out = run_capture(self_cmd() + ["--engine", "youtube-dl", "--version"])
    return _first_line(out) if rc == 0 else f"錯誤: {_first_line(out)}"


def ver_ffmpeg() -> str | None:
    p = find_file("ffmpeg.exe")
    if not p:
        return None
    rc, out = run_capture([str(p), "-version"])
    m = re.search(r"ffmpeg version (\S+)", out)
    probe = p.with_name("ffprobe.exe")
    if rc == 0 and m and probe.exists():   # 兩個檔案一起更新，合併影音時都會用到
        rc, out = run_capture([str(probe), "-version"])
        out = f"ffprobe 無法執行 {out}"
    return m.group(1) if rc == 0 and m else f"錯誤: {_first_line(out) or f'exit {rc}'}"


def ver_deno() -> str | None:
    p = find_file("deno.exe")
    if not p:
        return None
    rc, out = run_capture([str(p), "--version"])
    line = _first_line(out)
    return line if rc == 0 and re.match(r"deno \d", line) else f"錯誤: {line or f'exit {rc}'}"


# ---------------------------------------------------------------- 更新器（每個元件多種方式）
GH = "https://github.com"


def upd_ytdlp_exe(log=print, progress=None, channel="stable") -> None:
    exe = BIN_DIR / "yt-dlp.exe"
    if exe.exists():
        log("  方式 1：yt-dlp 內建自我更新 (-U)")
        rc, out = run_capture([str(exe), "--update-to", channel], timeout=300)
        log("    " + out.strip().replace("\n", "\n    "))
        if rc == 0:
            return
    log("  方式 2：從 GitHub Releases 直接下載 yt-dlp.exe")
    repo = "yt-dlp/yt-dlp" if channel == "stable" else "yt-dlp/yt-dlp-nightly-builds"
    download(f"{GH}/{repo}/releases/latest/download/yt-dlp.exe", exe, log, progress)


def _pypi_wheel(pkg: str, log) -> tuple[str, str, str | None]:
    data = fetch_json(f"https://pypi.org/pypi/{pkg}/json", log)
    ver = data["info"]["version"]
    for f in data["urls"]:
        if f["packagetype"] == "bdist_wheel" and f["filename"].endswith("py3-none-any.whl"):
            return ver, f["url"], (f.get("digests") or {}).get("sha256")
    raise RuntimeError(f"PyPI 上找不到 {pkg} 的通用 wheel")


def upd_ytdlp_module(log=print, progress=None, channel="stable") -> None:
    try:
        log("  方式 1：從 PyPI 下載 yt-dlp 與 yt-dlp-ejs wheel")
        for pkg, fname in (("yt-dlp", "yt_dlp.zip"), ("yt-dlp-ejs", "yt_dlp_ejs.zip")):
            ver, url, digest = _pypi_wheel(pkg, log)
            download(url, PYLIB_DIR / fname, log, progress, sha256=digest)
            log(f"    {pkg} {ver} ✔")
        return
    except Exception as e:  # noqa: BLE001
        log(f"    PyPI 失敗：{e}")
    log("  方式 2：從 GitHub 下載 yt-dlp zipimport 版本")
    download(f"{GH}/yt-dlp/yt-dlp/releases/latest/download/yt-dlp", PYLIB_DIR / "yt_dlp.zip", log, progress)


def ver_pytubefix() -> str | None:
    if why := _module_problem(("pytubefix.zip", "pytubefix")):
        return f"錯誤: 更新檔損壞，目前使用內建版：{why}"
    rc, out = run_capture(self_cmd() + ["--engine", "pytubefix", "--version"])
    src = "已更新版" if (PYLIB_DIR / "pytubefix.zip").exists() else "內建版"
    lines = [l for l in out.splitlines() if l.strip() and "Warning" not in l]
    return f"{lines[-1].strip()} ({src})" if rc == 0 and lines else f"錯誤: {_first_line(out)}"


def upd_pytubefix(log=print, progress=None, channel="stable") -> None:
    log("  方式 1：從 PyPI 下載 pytubefix wheel")
    try:
        ver, url, digest = _pypi_wheel("pytubefix", log)
        download(url, PYLIB_DIR / "pytubefix.zip", log, progress, sha256=digest)
        log(f"    pytubefix {ver} ✔")
        return
    except Exception as e:  # noqa: BLE001
        log(f"    PyPI 失敗：{e}")
    log("  方式 2：從 GitHub 下載原始碼封存")
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as td:
        z = download(f"{GH}/JuanBindez/pytubefix/archive/refs/heads/main.zip", Path(td) / "src.zip", log, progress)
        # 重新包成「pytubefix/ 在根目錄」的 zip，才能直接加入 sys.path
        out = Path(td) / "pytubefix.zip"
        with zipfile.ZipFile(z) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
            for info in src.infolist():
                parts = info.filename.split("/", 1)
                if len(parts) == 2 and parts[1].startswith("pytubefix/") and not info.is_dir():
                    dst.writestr(parts[1], src.read(info))
        os.replace(out, PYLIB_DIR / "pytubefix.zip")


def edge_version() -> str | None:
    """已安裝的 Microsoft Edge 版本（從安裝目錄的版本資料夾判斷）。"""
    for root in (Path(r"C:\Program Files (x86)\Microsoft\Edge\Application"),
                 Path(r"C:\Program Files\Microsoft\Edge\Application")):
        if (root / "msedge.exe").exists():
            vers = [d.name for d in root.iterdir() if d.is_dir() and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", d.name)]
            if vers:
                return max(vers, key=lambda v: tuple(map(int, v.split("."))))
    return None


NUGET = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2"


def ver_webview2() -> str | None:
    """內嵌瀏覽器：系統的 WebView2 執行環境＋本程式的 WebView2Loader。"""
    loader = find_file("WebView2Loader.dll")
    if not loader:
        return None
    try:
        from .sites.webview2 import runtime_version
        rt = runtime_version()
    except Exception:  # noqa: BLE001
        rt = None
    vf = loader.with_name("WebView2Loader.version")
    lv = vf.read_text(encoding="utf-8").strip() if vf.exists() else "已安裝"
    if not rt:
        return f"沒有 WebView2 執行環境（將改用 Edge）；Loader {lv}"
    return f"執行環境 {rt}；Loader {lv}"


def upd_webview2(log=print, progress=None, channel="stable") -> None:
    """WebView2 執行環境由 Windows / Edge 自動更新；這裡更新本程式的 WebView2Loader.dll（微軟官方 NuGet 套件）。"""
    errors = []
    try:
        log("  方式 1：NuGet（Microsoft.Web.WebView2 最新穩定版）")
        idx = fetch_json(f"{NUGET}/index.json", log)
        ver = [v for v in idx["versions"] if "-" not in v][-1]
        urls = [f"{NUGET}/{ver}/microsoft.web.webview2.{ver}.nupkg"]
    except Exception as e:  # noqa: BLE001
        errors.append(f"NuGet 索引：{e}")
        ver, urls = "latest", []
    urls.append("https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2")
    for i, url in enumerate(urls, 1):
        try:
            with tempfile.TemporaryDirectory(dir=DATA_DIR) as td:
                z = download(url, Path(td) / "pkg.zip", log, progress)
                with zipfile.ZipFile(z) as zf:
                    name = next(n for n in zf.namelist() if n.lower().endswith("win-x64/native/webview2loader.dll"))
                    tmp = BIN_DIR / "WebView2Loader.dll.new"
                    tmp.write_bytes(zf.read(name))
                os.replace(tmp, BIN_DIR / "WebView2Loader.dll")
            (BIN_DIR / "WebView2Loader.version").write_text(ver, encoding="utf-8")
            log(f"    WebView2Loader {ver} ✔")
            return
        except Exception as e:  # noqa: BLE001
            errors.append(f"{url}: {e}")
            log(f"    方式 {i} 失敗：{e}")
    raise RuntimeError("; ".join(errors))


def upd_youtube_dl(log=print, progress=None, channel="stable") -> None:
    dest = BIN_DIR / "youtube-dl"
    try:
        log("  方式 1：ytdl-nightly 最新版（GitHub 直連）")
        download(f"{GH}/ytdl-org/ytdl-nightly/releases/latest/download/youtube-dl", dest, log, progress)
        return
    except Exception as e:  # noqa: BLE001
        log(f"    失敗：{e}")
    log("  方式 2：透過 GitHub API 尋找最新附件")
    rel = fetch_json("https://api.github.com/repos/ytdl-org/ytdl-nightly/releases/latest", log)
    for a in rel.get("assets", []):
        if a["name"] == "youtube-dl":
            download(a["browser_download_url"], dest, log, progress)
            return
    raise RuntimeError("找不到 youtube-dl 附件")


FFMPEG_SOURCES = [
    ("yt-dlp FFmpeg-Builds", f"{GH}/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"),
    ("BtbN FFmpeg-Builds", f"{GH}/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"),
    ("gyan.dev", "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"),
]


def upd_ffmpeg(log=print, progress=None, channel="stable") -> None:
    errors = []
    for i, (name, url) in enumerate(FFMPEG_SOURCES, 1):
        log(f"  方式 {i}：{name}")
        try:
            with tempfile.TemporaryDirectory(dir=DATA_DIR) as td:
                z = download(url, Path(td) / "ffmpeg.zip", log, progress)
                got = _extract_from_zip(z, ["ffmpeg.exe", "ffprobe.exe"], BIN_DIR)
                if missing := {"ffmpeg.exe", "ffprobe.exe"} - set(got):
                    raise RuntimeError(f"壓縮檔內找不到 {'、'.join(sorted(missing))}")
            v = ver_ffmpeg()
            if _bad(v):  # 這個來源的版本無法執行 → 換下一個來源
                raise RuntimeError(f"下載的 ffmpeg 無法執行：{v}")
            return
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            log(f"    失敗：{e}")
    raise RuntimeError("; ".join(errors))


def upd_deno(log=print, progress=None, channel="stable") -> None:
    try:
        log("  方式 1：從 GitHub Releases 下載 deno")
        with tempfile.TemporaryDirectory(dir=DATA_DIR) as td:
            z = download(f"{GH}/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip",
                         Path(td) / "deno.zip", log, progress)
            if "deno.exe" not in _extract_from_zip(z, ["deno.exe"], BIN_DIR):
                raise RuntimeError("壓縮檔內找不到 deno.exe")
        return
    except Exception as e:  # noqa: BLE001
        log(f"    失敗：{e}")
    exe = BIN_DIR / "deno.exe"
    if not exe.exists():
        raise RuntimeError("deno 無法下載")
    log("  方式 2：deno upgrade")
    rc, out = run_capture([str(exe), "upgrade"], timeout=600)
    log("    " + out.strip()[-500:])
    if rc != 0:
        raise RuntimeError("deno upgrade 失敗")


# key, 顯示名稱, 版本函式, 更新函式, 說明
COMPONENTS = [
    ("yt-dlp", "yt-dlp（獨立執行檔）", ver_ytdlp_exe, upd_ytdlp_exe, "主要下載引擎"),
    ("yt-dlp-module", "yt-dlp（內建 Python 模組）", ver_ytdlp_module, upd_ytdlp_module, "備援引擎（yt-dlp Python 版）"),
    ("pytubefix", "pytubefix", ver_pytubefix, upd_pytubefix, "獨立的 YouTube 下載引擎"),
    ("youtube-dl", "youtube-dl（nightly）", ver_youtube_dl, upd_youtube_dl, "最後手段的備援引擎"),
    ("ffmpeg", "FFmpeg / FFprobe", ver_ffmpeg, upd_ffmpeg, "合併影音、轉檔、嵌入封面"),
    ("deno", "Deno（JS 執行環境）", ver_deno, upd_deno, "yt-dlp / pytubefix 解 YouTube 簽章所需"),
    ("webview2", "WebView2（內嵌瀏覽器）", ver_webview2, upd_webview2, "網站解析 / 嗅探用的內嵌瀏覽器，全程不顯示任何視窗"),
]


COMPONENT_FILES = {
    "yt-dlp": [BIN_DIR / "yt-dlp.exe"],
    "yt-dlp-module": [PYLIB_DIR / "yt_dlp.zip", PYLIB_DIR / "yt_dlp_ejs.zip"],
    "youtube-dl": [BIN_DIR / "youtube-dl"],
    "pytubefix": [PYLIB_DIR / "pytubefix.zip"],
    "ffmpeg": [BIN_DIR / "ffmpeg.exe", BIN_DIR / "ffprobe.exe"],
    "deno": [BIN_DIR / "deno.exe"],
    "webview2": [BIN_DIR / "WebView2Loader.dll", BIN_DIR / "WebView2Loader.version"],
}


def _bad(v) -> bool:
    return not v or str(v).startswith("錯誤")


def safe_update(key, ufn, vfn, log=print, progress=None, channel="stable"):
    """更新前備份；新版無法執行（例如剛發布、尚無信譽而被 Windows 封鎖）就還原舊版。"""
    files = COMPONENT_FILES.get(key, [])
    baks = []
    absent = [f for f in files if not f.exists()]   # 更新前不存在的檔案，失敗時要移除
    for f in files:
        if f.exists():
            b = f.with_name(f.name + ".bak")
            shutil.copy2(f, b)
            baks.append((f, b))
    try:
        ufn(log=log, progress=progress, channel=channel)
        v = vfn()
        if _bad(v):
            raise RuntimeError(f"新版本無法執行（可能被 Windows 智慧型應用程式控制封鎖）：{v}")
        return v
    except Exception:
        for f, b in baks:
            try:
                os.replace(b, f)
                log(f"  ↳ 已還原舊版 {f.name}")
            except OSError as e:
                log(f"  ↳ 還原 {f.name} 失敗：{e}")
        baks = []
        for f in absent:
            try:
                if f.exists():
                    f.unlink()
                    log(f"  ↳ 已移除無法使用的 {f.name}")
            except OSError as e:
                log(f"  ↳ 移除 {f.name} 失敗：{e}")
        raise
    finally:
        for _f, b in baks:
            try:
                b.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------- 設定
DEFAULT_SETTINGS = {
    "out_dir": str(Path.home() / "Downloads" / "萬用下載"),
    "mode": "video",
    "v_quality": "最佳",
    "v_container": "mp4",
    "v_compat": False,
    "a_format": "mp3",
    "a_quality": "最佳",
    "embed_thumb": True,
    "embed_meta": True,
    "subs": False,
    "sub_mode": "none",          # yt-dlp 類引擎：none / embed / separate / only
    "site_sub_mode": "separate",
    "browser_backend": "webview2",   # 網站解析 / 嗅探用的瀏覽器：webview2（內嵌，預設）/ edge
    "rate_limit": 0,             # KB/s，0 = 不限
    "theme": "auto",             # auto / light / dark
    "clipboard_watch": True,
    "notify": True,
    "open_when_done": False,
    "preset": "",
    "sub_langs": "zh-Hant,zh-TW,zh-Hans,zh,en",
    "cookies": "不使用",
    "concurrency": 2,
    "engines": {},              # id -> 是否啟用（未列出 = 啟用）
    "engine_order": [],         # 空 = 預設順序
    "fetch_titles": True,
    "channel": "stable",
    "auto_update": True,
    "last_auto_update": 0,
}


def load_settings() -> dict:
    s = json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if "sub_mode" not in saved and saved.get("subs"):   # 舊版設定轉換
            saved["sub_mode"] = "embed"
        s.update(saved)
    except Exception:  # noqa: BLE001
        pass
    return s


def save_settings(s: dict) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def now() -> float:
    return time.time()
