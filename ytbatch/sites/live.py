"""互動式嗅探瀏覽器（類似 Video DownloadHelper / lj 影片下載器）。

開一個可正常操作的專用 Edge（獨立設定檔，可登入、保留 Cookie），以原生 CDP 自動附加到所有分頁、
跨網域 iframe 與 worker，即時收集頁面載入的媒體：HLS（m3u8）、DASH（mpd）、MP4/WebM/FLV、音訊。
偵測到的 HLS / DASH 會在背景讀取清單，判斷畫質、時長、DRM 與疑似廣告。

本模組不依賴 Tk；介面透過 on_event 回呼接收 ("media", MediaItem) / ("update", MediaItem) / ("status", str) / ("closed", None)。
"""
from __future__ import annotations

import itertools
import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import websocket

from . import GENERIC
from .browser import EDGE_FLAGS, PROFILE_ROOT, edge_binary, free_port, prepare_profile

SEGMENT_RE = re.compile(r"(?:\.(?:ts|m4s|m4f|aac|cmfv|cmfa)$)|(?:/(?:seg|segment|chunk|frag|fragment)[-_]?\d)|(?:[-_](?:seg|chunk|frag)[-_]?\d+\.)", re.I)
VIDEO_EXT = (".mp4", ".webm", ".mkv", ".flv", ".mov", ".m4v", ".avi", ".wmv")
AUDIO_EXT = (".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac", ".weba")
AD_HOSTS = tuple(GENERIC.get("ad_hosts") or ())


def classify(url: str, mime: str = "", rtype: str = "") -> str | None:
    """回傳 HLS / DASH / 影片 / 音訊，或 None（不是可下載的完整媒體）。"""
    if not url.startswith(("http://", "https://")):
        return None
    path = urlsplit(url).path.lower()
    mime = (mime or "").lower()
    if path.endswith(".m3u8") or "mpegurl" in mime:
        return "HLS"
    if path.endswith(".mpd") or "dash+xml" in mime:
        return "DASH"
    if SEGMENT_RE.search(path) or "mp2t" in mime or "iso.segment" in mime:
        return None
    if path.endswith(VIDEO_EXT) or mime.startswith("video/"):
        return "影片"
    if path.endswith(AUDIO_EXT) or mime.startswith("audio/"):
        return "音訊"
    return None


def _same_page(a: str, b: str) -> bool:
    """同一個頁面（忽略查詢參數與 # 片段；不少播放器頁面載入後會改寫網址參數）。"""
    sa, sb = urlsplit(a or ""), urlsplit(b or "")
    return bool(sa.netloc) and (sa.netloc, sa.path.rstrip("/")) == (sb.netloc, sb.path.rstrip("/"))


def is_ad_host(host: str) -> bool:
    host = (host or "").lower()
    return any(host == h or host.endswith("." + h) for h in AD_HOSTS)


@dataclass
class MediaItem:
    id: int
    url: str
    kind: str                       # HLS / DASH / 影片 / 音訊
    mime: str = ""
    size: int | None = None
    page_url: str = ""
    page_title: str = ""
    headers: dict = field(default_factory=dict)
    seen: float = field(default_factory=time.time)
    variants: list = field(default_factory=list)   # [(height, bandwidth, url)]
    height: int | None = None
    duration: float | None = None
    segments: int | None = None
    drm: bool = False
    child_of: int | None = None     # 是另一個 HLS 主清單底下的畫質分支
    ad: bool = False
    note: str = ""

    def quality(self) -> str:
        if self.variants:
            hs = sorted({h for h, _, _ in self.variants if h}, reverse=True)
            if hs:
                return f"{hs[0]}p" + (f"（另有 {'、'.join(f'{h}p' for h in hs[1:4])}）" if len(hs) > 1 else "")
            return f"{len(self.variants)} 種畫質"
        return f"{self.height}p" if self.height else ""

    def hidden_reason(self) -> str:
        if self.child_of is not None:
            return "畫質分支"
        if self.ad:
            return "疑似廣告"
        if self.size is not None and self.size < (300_000 if self.kind == "影片" else 50_000):
            return "小檔/片段"
        if self.duration is not None and self.duration < 30:
            return "短片（疑似廣告/預告）"
        return ""


class LiveSniffer:
    def __init__(self, on_event, profile: str = "live-profile"):
        self.on_event = on_event
        self.profile = PROFILE_ROOT / profile
        self.proc: subprocess.Popen | None = None
        self.ws = None
        self.ids = itertools.count(1)
        self.items: dict[str, MediaItem] = {}      # 去重鍵 -> item
        self.by_id: dict[int, MediaItem] = {}
        self.sessions: dict[str, dict] = {}        # sessionId -> {"target": id, "type": t, "parent": sid}
        self.targets: dict[str, dict] = {}         # targetId -> {"url", "title", "type"}
        self.req_headers: dict[tuple, dict] = {}   # (sid, requestId) -> headers
        self.pending: dict[int, list] = {}
        self.lock = threading.Lock()
        self.alive = False
        self.master_children: dict[str, int] = {}  # 變體網址（不含 query）-> 主清單 item id
        self.host = None                           # WebView2Host（互動視窗）
        self.kind = ""
        self.page_session = None                   # 頂層分頁的 CDP session（前往網址 / 上一頁用）
        self.callbacks: dict[int, object] = {}

    # ------------------------------------------------------------ 啟動 / 關閉
    def start(self, url: str | None = None):
        """優先開啟本程式自己的 WebView2「嗅探瀏覽器」視窗；不可用時改用專用 Edge。"""
        from .backend import preferred
        ws_url = None
        if preferred() == "webview2":
            try:
                from .webview2 import WebView2Host
                self.host = WebView2Host(PROFILE_ROOT / f"wv2-{self.profile.name}", width=1280, height=860,
                                         mute=False, interactive=True).start()
                with urllib.request.urlopen(f"http://127.0.0.1:{self.host.port}/json/version", timeout=5) as r:
                    ws_url = json.load(r)["webSocketDebuggerUrl"]
                self.kind = "webview2"
            except Exception as e:  # noqa: BLE001
                self.on_event("status", f"WebView2 無法使用（{e}），改用 Edge。")
                if self.host:
                    self.host.stop()
                self.host = None
        if not ws_url:
            ws_url = self._start_edge(url)
            self.kind = "edge"
        self.ws = websocket.create_connection(ws_url, suppress_origin=True, timeout=0.5)
        self.alive = True
        threading.Thread(target=self._reader, daemon=True).start()
        self.send("Target.setDiscoverTargets", {"discover": True})
        res = self.call("Target.getTargets")
        for t in (res or {}).get("targetInfos", []):
            self._target_info(t)
            if t["type"] == "page":
                r = self.call("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True}) or {}
                if r.get("sessionId") and not self.page_session:
                    self.page_session = r["sessionId"]
        if url and self.kind == "webview2":
            self.navigate(url)
        self.on_event("status", "嗅探瀏覽器已開啟：在裡面正常瀏覽並播放影片，偵測到的媒體會即時出現在清單中。")

    def _start_edge(self, url) -> str:
        port = free_port()
        prepare_profile(self.profile)
        flags = [f for f in EDGE_FLAGS if f != "--mute-audio"]   # 互動瀏覽要有聲音
        self.proc = subprocess.Popen([str(edge_binary()), f"--remote-debugging-port={port}",
                                      "--remote-debugging-address=127.0.0.1", f"--user-data-dir={self.profile}",
                                      *flags, "--new-window", url or "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(150):
            if self.proc.poll() is not None:
                raise RuntimeError("嗅探瀏覽器無法啟動（可能已經開著一個）。")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=0.5) as r:
                    return json.load(r)["webSocketDebuggerUrl"]
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("嗅探瀏覽器啟動逾時。")

    def stop(self):
        self.alive = False
        if self.host:
            self.host.stop()
        else:
            try:
                if self.ws:
                    self.ws.send(json.dumps({"id": 999999, "method": "Browser.close"}))
            except Exception:  # noqa: BLE001
                pass
            try:
                if self.proc:
                    self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
        try:
            if self.ws:
                self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    def navigate(self, url: str):
        """WebView2：在嗅探瀏覽器中前往網址；Edge：開新分頁。"""
        if self.kind == "webview2" and self.page_session:
            self.send("Page.navigate", {"url": url}, self.page_session)
        else:
            self.send("Target.createTarget", {"url": url})

    def back(self):
        if not self.page_session:
            return
        h = self.call("Page.getNavigationHistory", {}, self.page_session) or {}
        i, entries = h.get("currentIndex", 0), h.get("entries", [])
        if i > 0:
            self.send("Page.navigateToHistoryEntry", {"entryId": entries[i - 1]["id"]}, self.page_session)

    def reload(self):
        if self.page_session:
            self.send("Page.reload", {}, self.page_session)
    # ------------------------------------------------------------ CDP
    def send(self, method, params=None, session=None, callback=None) -> int:
        mid = next(self.ids)
        if callback:
            self.callbacks[mid] = callback   # 回應到達時在讀取執行緒呼叫（不可在裡面做阻塞的 call）
        msg = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        with self.lock:
            self.ws.send(json.dumps(msg))
        return mid

    def call(self, method, params=None, session=None, timeout=10):
        ev = threading.Event()
        box: list = [ev, None]
        mid = next(self.ids)
        self.pending[mid] = box
        msg = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        with self.lock:
            self.ws.send(json.dumps(msg))
        ev.wait(timeout)
        self.pending.pop(mid, None)
        return box[1]

    def _reader(self):
        self.close_reason = ""
        while self.alive:
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception as e:  # noqa: BLE001  使用者關掉瀏覽器
                self.close_reason = f"{type(e).__name__}: {e}"
                break
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if "id" in msg:
                cb = self.callbacks.pop(msg["id"], None)
                if cb:
                    try:
                        cb(msg.get("result") or {})
                    except Exception:  # noqa: BLE001
                        pass
                    continue
                box = self.pending.get(msg["id"])
                if box:
                    box[1] = msg.get("result")
                    box[0].set()
                continue
            try:
                self._event(msg)
            except Exception:  # noqa: BLE001
                pass
        self.alive = False
        self.on_event("closed", None)

    def _poll_title(self, sid):
        if not self.alive or sid not in self.sessions:
            return
        self.send("Runtime.evaluate", {"expression": "[location.href, document.title]", "returnByValue": True},
                  sid, callback=lambda res, sid=sid: self._apply_title(sid, res))

    def _apply_title(self, sid, res):
        val = (res.get("result") or {}).get("value")
        if not isinstance(val, list) or len(val) != 2:
            return
        href, title = val
        tid = self.sessions.get(sid, {}).get("target")
        if tid in self.targets:
            self.targets[tid].update(url=href, title=title)
        if title and "://" not in title and not ("/" in title and " " not in title):
            for it in self.items.values():
                if _same_page(it.page_url, href) and it.page_title != title:
                    it.page_title = title
                    self.on_event("update", it)

    def _target_info(self, t):
        self.targets[t["targetId"]] = {"url": t.get("url", ""), "title": t.get("title", ""), "type": t.get("type")}

    def _page_of(self, sid):
        """往上找到所屬的頂層分頁 targetId。"""
        seen = set()
        while sid and sid not in seen:
            seen.add(sid)
            s = self.sessions.get(sid)
            if not s:
                return None
            if s["type"] == "page":
                return s["target"]
            sid = s["parent"]
        return None

    def _event(self, msg):
        m, p, sid = msg.get("method"), msg.get("params", {}), msg.get("sessionId")
        if m == "Target.targetCreated":
            t = p["targetInfo"]
            self._target_info(t)
            if t["type"] == "page":
                self.send("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True})
        elif m == "Target.targetInfoChanged":
            t = p["targetInfo"]
            self._target_info(t)
            title = t.get("title") or ""
            if t.get("type") == "page" and title and "://" not in title and not ("/" in title and " " not in title):
                for it in self.items.values():   # 標題載入後記到該頁的媒體上（換頁後仍保留正確名稱）
                    if _same_page(it.page_url, t.get("url", "")) and it.page_title != title:
                        it.page_title = title
                        self.on_event("update", it)
        elif m == "Target.attachedToTarget":
            child, info = p["sessionId"], p["targetInfo"]
            self._target_info(info)
            self.sessions[child] = {"target": info["targetId"], "type": info["type"], "parent": sid}
            if info["type"] == "page" and sid is None:
                self.page_session = child
            if info["type"] == "page":
                self.send("Page.enable", {}, child)   # 用頁面載入事件主動取得標題（WebView2 不送 targetInfoChanged）
            if info["type"] in ("page", "iframe", "worker", "service_worker", "shared_worker"):
                self.send("Network.enable", {}, child)
                if info["type"] in ("page", "iframe"):
                    self.send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                                       "flatten": True}, child)
            self.send("Runtime.runIfWaitingForDebugger", {}, child)
        elif m in ("Page.loadEventFired", "Page.domContentEventFired") and self.sessions.get(sid, {}).get("type") == "page":
            self._poll_title(sid)
            threading.Timer(3.0, self._poll_title, (sid,)).start()   # 有些網頁的標題是腳本稍後才設定
        elif m == "Target.detachedFromTarget":
            self.sessions.pop(p.get("sessionId"), None)
        elif m == "Network.requestWillBeSent":
            req = p["request"]
            self.req_headers[(sid, p["requestId"])] = {
                k: v for k, v in req.get("headers", {}).items() if k.lower() in ("referer", "origin", "user-agent")}
            if len(self.req_headers) > 20000:
                self.req_headers.clear()
            kind = classify(req["url"], "", p.get("type", ""))
            if kind in ("HLS", "DASH"):
                self._found(req["url"], kind, "", None, sid, p["requestId"])
        elif m == "Network.responseReceived":
            r = p["response"]
            if not (200 <= r.get("status", 0) < 300):
                return
            kind = classify(r["url"], r.get("mimeType", ""), p.get("type", ""))
            if kind:
                hdr = {k.lower(): v for k, v in (r.get("headers") or {}).items()}
                size = None
                if kind in ("HLS", "DASH"):   # 清單檔本身的大小沒有意義
                    hdr = {}
                cr = re.search(r"/(\d+)\s*$", hdr.get("content-range", ""))
                if cr:
                    size = int(cr.group(1))
                elif hdr.get("content-length", "").isdigit() and r.get("status") == 200:
                    size = int(hdr["content-length"])
                self._found(r["url"], kind, r.get("mimeType", ""), size, sid, p["requestId"])

    # ------------------------------------------------------------ 媒體整理
    @staticmethod
    def _key(url: str) -> str:
        sp = urlsplit(url)
        return f"{sp.netloc}{sp.path}"   # 同一檔案常帶不同的 token / range 參數

    def _found(self, url, kind, mime, size, sid, request_id):
        key = self._key(url)
        page_id = self._page_of(sid)
        page = self.targets.get(page_id, {}) if page_id else {}
        item = self.items.get(key)
        if item:
            changed = False
            if size and not item.size:
                item.size, changed = size, True
            if item.url != url:   # 保留最新的網址（token 較新）
                item.url, changed = url, True
            if changed:
                self.on_event("update", item)
            return
        headers = dict(self.req_headers.get((sid, request_id), {}))
        item = MediaItem(next(self.ids), url, kind, mime, size, page.get("url", ""), page.get("title", ""), headers)
        item.ad = is_ad_host(urlsplit(url).hostname)
        parent = self.master_children.get(key)
        if parent is not None:
            item.child_of = parent
        self.items[key] = item
        self.by_id[item.id] = item
        self.on_event("media", item)
        if kind in ("HLS", "DASH") and not item.ad:
            threading.Thread(target=self._probe, args=(item,), daemon=True).start()

    def page_title_for(self, item: MediaItem) -> str:
        """來源頁目前的標題（偵測當下標題可能還沒載入）；拿不到有意義的標題時用媒體檔名或網站名稱。"""
        title = item.page_title
        for t in self.targets.values():
            if t.get("type") == "page" and _same_page(t.get("url", ""), item.page_url) and t.get("title"):
                title = t["title"]
        looks_like_url = not title or title == item.page_url or "://" in title or (
            " " not in title and "/" in title) or title == urlsplit(item.page_url).hostname
        if looks_like_url:
            stem = urlsplit(item.url).path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            if len(stem) > 3 and stem.lower() not in ("index", "master", "playlist", "video", "manifest", "chunklist"):
                return stem
            return (urlsplit(item.page_url).hostname or "video").removeprefix("www.")
        return title

    def cookies_for(self, *urls) -> list:
        """目前瀏覽器中，與這些網址相關的 Cookie（下載時帶上）。"""
        res = self.call("Storage.getCookies") or {}
        hosts = {(urlsplit(u).hostname or "").lower() for u in urls if u}
        out = []
        for c in res.get("cookies", []):
            d = c.get("domain", "").lstrip(".").lower()
            if any(h == d or h.endswith("." + d) for h in hosts):
                out.append({k: c.get(k) for k in ("name", "value", "domain", "path", "expires", "secure")})
        return out

    def _fetch(self, item: MediaItem, url: str, limit=2_000_000) -> str:
        h = {k: v for k, v in item.headers.items()}
        h.setdefault("User-Agent", "Mozilla/5.0")
        cookies = self.cookies_for(url)
        if cookies:
            h["Cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
        import ssl
        from .. import core
        last = None
        for ctx in core._ssl_contexts():   # 系統憑證 → certifi（Windows 常缺中繼憑證）
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=15, context=ctx) as r:
                    return r.read(limit).decode("utf-8", "replace")
            except urllib.error.URLError as e:
                if not isinstance(e.reason, ssl.SSLError):
                    raise
                last = e
        raise last

    def _probe(self, item: MediaItem):
        try:
            text = self._fetch(item, item.url)
            if item.kind == "HLS":
                self._parse_hls(item, text)
            else:
                self._parse_dash(item, text)
        except Exception as e:  # noqa: BLE001
            item.note = f"無法讀取清單：{type(e).__name__}"
        self.on_event("update", item)

    def _parse_hls(self, item: MediaItem, text: str):
        if "#EXT-X-STREAM-INF" in text:
            lines = text.splitlines()
            for i, line in enumerate(lines):
                if line.startswith("#EXT-X-STREAM-INF"):
                    res = re.search(r"RESOLUTION=(\d+)x(\d+)", line)
                    bw = re.search(r"BANDWIDTH=(\d+)", line)
                    nxt = next((l.strip() for l in lines[i + 1:] if l.strip() and not l.startswith("#")), None)
                    if nxt:
                        vurl = urljoin(item.url, nxt)
                        item.variants.append((int(res.group(2)) if res else None, int(bw.group(1)) if bw else 0, vurl))
                        k = self._key(vurl)
                        self.master_children[k] = item.id
                        child = self.items.get(k)
                        if child and child.id != item.id:
                            child.child_of = item.id
                            self.on_event("update", child)
            item.variants.sort(key=lambda v: (v[0] or 0, v[1]), reverse=True)
            if "SESSION-KEY" in text and re.search(r"KEYFORMAT=\"(?!identity)", text):
                item.drm = True
            if item.variants:   # 時長要看分支清單
                try:
                    sub = self._fetch(item, item.variants[0][2])
                    self._media_playlist(item, sub)
                except Exception:  # noqa: BLE001
                    pass
        else:
            self._media_playlist(item, text)

    def _media_playlist(self, item: MediaItem, text: str):
        durs = [float(x) for x in re.findall(r"#EXTINF:\s*([\d.]+)", text)]
        if durs:
            item.duration = sum(durs)
            item.segments = len(durs)
        key = re.search(r"#EXT-X-KEY:([^\n]+)", text)
        if key and ("SAMPLE-AES" in key.group(1) or re.search(r'KEYFORMAT="(?!identity)', key.group(1))):
            item.drm = True
        if "#EXT-X-ENDLIST" not in text and durs:
            item.note = "直播串流"

    def _parse_dash(self, item: MediaItem, text: str):
        hs = sorted({int(h) for h in re.findall(r'<Representation[^>]*\bheight="(\d+)"', text)}, reverse=True)
        item.variants = [(h, 0, item.url) for h in hs]
        d = re.search(r'mediaPresentationDuration="PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?"', text)
        if d:
            item.duration = int(d.group(1) or 0) * 3600 + int(d.group(2) or 0) * 60 + float(d.group(3) or 0)
        if "ContentProtection" in text:
            item.drm = True   # 有加密保護（Widevine / PlayReady 等），無法下載
