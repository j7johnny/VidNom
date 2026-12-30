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

from . import GENERIC, media_key, query_params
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


# 與「是哪一部影片」無關的頁面參數（播放位置、來源追蹤）
PAGE_NOISE = re.compile(r"t|time_continue|si|feature|pp|ab_channel|utm_.+", re.I)
PAGE_IDENTITY = re.compile(r"v|id|vid|video_?id|viewkey", re.I)   # 明確指出影片的參數：有無也必須一致


def _params(url: str) -> dict[str, list[str]]:
    d: dict[str, list[str]] = {}
    for k, v in query_params(url):
        d.setdefault(k, []).append(v)
    return d


def _is_branch(url: str, listed: str) -> bool:
    """url 是否為主清單列出的分支 listed；播放器請求時可以多帶參數，但清單已有的參數必須相同。"""
    a, b = urlsplit(url), urlsplit(listed)
    if (a.netloc, a.path) != (b.netloc, b.path):
        return False
    have = _params(url)
    return all(have.get(k) == v for k, v in _params(listed).items())


def _same_page(a: str, b: str) -> bool:
    """同一個頁面。不少播放器頁面載入後會增減網址參數，因此只看兩邊都有的參數：
    值不同（例如 watch?v=A 與 watch?v=B）就是不同頁面。"""
    sa, sb = urlsplit(a or ""), urlsplit(b or "")
    if not sa.netloc or (sa.netloc, sa.path.rstrip("/")) != (sb.netloc, sb.path.rstrip("/")):
        return False
    qa, qb = _params(a), _params(b)
    return all(qa.get(k) == qb.get(k) for k in qa.keys() | qb.keys()
               if PAGE_IDENTITY.fullmatch(k) or (k in qa and k in qb and not PAGE_NOISE.fullmatch(k)))


def _require_http(url: str) -> None:
    if urlsplit(url).scheme.lower() not in ("http", "https"):
        raise ValueError("播放清單指向非 http(s) 位址，已略過。")


def _cookie_host_ok(c: dict, url: str) -> bool:
    """網域範圍：有前導點的 Cookie 適用子網域，沒有的只限同一主機。"""
    host, dom = (urlsplit(url).hostname or "").lower(), (c.get("domain") or "").lower()
    return (host == dom[1:] or host.endswith(dom)) if dom.startswith(".") else bool(dom) and host == dom


def _cookie_applies(c: dict, url: str) -> bool:
    """瀏覽器對這個網址是否會送出這個 Cookie（網域、路徑、Secure）。"""
    sp = urlsplit(url)
    if not _cookie_host_ok(c, url) or (c.get("secure") and sp.scheme.lower() != "https"):
        return False
    path, scope = sp.path or "/", c.get("path") or "/"
    return path == scope or (path.startswith(scope) and (scope.endswith("/") or path[len(scope)] == "/"))


class _ScopedRedirect(urllib.request.HTTPRedirectHandler):
    """重新導向時依新網址重新決定 Cookie，而不是把原本的 Cookie 帶過去。"""

    def __init__(self, cookie_header):
        self.cookie_header = cookie_header

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _require_http(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and (ck := self.cookie_header(newurl)):
            new.add_unredirected_header("Cookie", ck)
        return new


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
        self.master_children: dict[str, tuple[str, int]] = {}  # 變體的 media_key -> (變體網址, 主清單 item id)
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
    def _found(self, url, kind, mime, size, sid, request_id):
        key = media_key(url)   # 同一檔案常帶不同的 token / range 參數
        page_id = self._page_of(sid)
        page = self.targets.get(page_id, {}) if page_id else {}
        item = self.items.get(key)
        if (item and item.url != url and item.page_url and page.get("url")
                and not _same_page(item.page_url, page["url"])):
            key = f"{key}#{media_key(page['url'])}"   # 只差 token 但來自不同影片頁：可能是另一部影片
            item = self.items.get(key)
        if item:
            changed = False
            if size and not item.size:
                item.size, changed = size, True
            if item.url != url:   # 保留最新的網址（token 較新）與對應的標頭
                item.url, changed = url, True
                item.headers = dict(self.req_headers.get((sid, request_id), {})) or item.headers
            if changed:
                self.on_event("update", item)
            return
        headers = dict(self.req_headers.get((sid, request_id), {}))
        item = MediaItem(next(self.ids), url, kind, mime, size, page.get("url", ""), page.get("title", ""), headers)
        item.ad = is_ad_host(urlsplit(url).hostname)
        parents = [v for v in list(self.master_children.values()) if _is_branch(url, v[0])]
        if parents:   # 多個符合時取參數最完整的
            item.child_of = max(parents, key=lambda v: len(query_params(v[0])))[1]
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
        """目前瀏覽器中，與這些網址的主機相關的 Cookie（交給下載器，由它依路徑與 Secure 決定何時送出）。"""
        res = self.call("Storage.getCookies") or {}
        return [{k: c.get(k) for k in ("name", "value", "domain", "path", "expires", "secure")}
                for c in res.get("cookies", []) if any(_cookie_host_ok(c, u) for u in urls if u)]

    def _cookie_header(self, url: str) -> str:
        return "; ".join(f"{c['name']}={c['value']}" for c in self.cookies_for(url) if _cookie_applies(c, url))

    def _fetch(self, item: MediaItem, url: str, limit=2_000_000) -> str:
        _require_http(url)   # 清單內容由網站決定，不可讓它開啟 file:// 等本機資源
        h = {k: v for k, v in item.headers.items()}
        h.setdefault("User-Agent", "Mozilla/5.0")
        cookie = self._cookie_header(url)
        import ssl
        from .. import core
        last = None
        for ctx in core._ssl_contexts():   # 系統憑證 → certifi（Windows 常缺中繼憑證）
            try:
                req = urllib.request.Request(url, headers=h)
                if cookie:
                    req.add_unredirected_header("Cookie", cookie)
                opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),
                                                     _ScopedRedirect(self._cookie_header))
                with opener.open(req, timeout=15) as r:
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
                        if not vurl.lower().startswith(("http://", "https://")):
                            continue
                        item.variants.append((int(res.group(2)) if res else None, int(bw.group(1)) if bw else 0, vurl))
                        self.master_children[media_key(vurl)] = (vurl, item.id)
                        for child in list(self.items.values()):
                            if child.id != item.id and child.child_of is None and _is_branch(child.url, vurl):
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
