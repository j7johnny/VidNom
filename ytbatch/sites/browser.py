"""Javrate 解析核心與共用 Edge 工具（移植自 javrate下載器 v0.2.1 的 downloader.py）。

做法：以一般方式啟動「本程式專用」的 Edge（獨立設定檔，不碰使用者自己的 Edge），
經只監聽 localhost 的除錯連線接手，收集播放器實際載入的串流；下載期間持續轉送播放器
發出的短效 token。沒有繞過登入、網站驗證或 DRM 的功能。
"""
from __future__ import annotations

import base64
import ctypes
import http.cookiejar
import json
import re
import socket
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import urlopen

import yt_dlp

from .. import core

PROFILE_ROOT = core.DATA_DIR / "browser"
DEBUG = bool(__import__('os').environ.get('UNIVDL_DEBUG'))

BACKGROUND_PLAYER = r'''
if (/challenges\.cloudflare\.com|\/cdn-cgi\/challenge/i.test(location.href)
    || /請稍候|just a moment|attention required|cloudflare/i.test(document.title)
    || document.querySelector('#challenge-running, #challenge-stage, #cf-chl-widget')) {
  return;
}
if (!window.__javrateDownloaderKeepPlaying) {
  window.__javrateDownloaderKeepPlaying = true;
  const originalPause = HTMLMediaElement.prototype.pause;
  HTMLMediaElement.prototype.pause = function() {
    if (!document.hasFocus() && !this.ended && this.readyState >= 2) return;
    return originalPause.call(this);
  };
  window.addEventListener('blur', e => e.stopImmediatePropagation(), true);
  document.addEventListener('visibilitychange', e => e.stopImmediatePropagation(), true);
  setInterval(() => {
    if (!document.hasFocus()) {
      document.querySelectorAll('video').forEach(v => {
        v.muted = true;
        v.volume = 0;
        if (v.paused && !v.ended && (v.currentSrc || v.src)) {
          const promise = v.play();
          if (promise && promise.catch) promise.catch(() => {});
        }
      });
      if (![...document.querySelectorAll('video')].some(v => !v.paused)) {
        const button = document.querySelector('.vjs-big-play-button, .plyr__control--overlaid, .jw-icon-display');
        if (button) button.click();
      }
    }
  }, 1000);
}
'''


class Cancelled(Exception):
    pass


def check_cancel(cancel):
    if cancel.is_set():
        raise Cancelled('已取消。')


def edge_binary() -> Path:
    for p in (Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'),
              Path('C:/Program Files/Microsoft/Edge/Application/msedge.exe')):
        if p.exists():
            return p
    raise RuntimeError('找不到 Microsoft Edge，請先安裝 Edge。')


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


EDGE_FLAGS = ['--no-first-run', '--no-default-browser-check', '--hide-crash-restore-bubble',
              '--disable-session-crashed-bubble', '--mute-audio',
              '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
              '--disable-backgrounding-occluded-windows']


def prepare_profile(profile: Path) -> None:
    """把專用設定檔標記為「正常結束」。工作被強制停止後，Edge 下次啟動才不會還原舊分頁或跳出還原提示。"""
    profile.mkdir(parents=True, exist_ok=True)
    pref = profile / 'Default' / 'Preferences'
    try:
        data = json.loads(pref.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    changed = False
    prof = data.setdefault('profile', {})
    if prof.get('exit_type') != 'Normal' or not prof.get('exited_cleanly', True):
        prof['exit_type'] = 'Normal'
        prof['exited_cleanly'] = True
        data.setdefault('session', {})['restore_on_startup'] = 5   # 開新分頁，不還原
        changed = True
    # Edge 會記住上次的視窗位置並優先使用；一律改回畫面外，避免啟動時閃現在螢幕上
    wp = data.setdefault('browser', {}).get('window_placement') or {}
    if wp.get('left', 0) > -30000 or wp.get('maximized'):
        data['browser']['window_placement'] = {'left': -32000, 'top': -32000, 'right': -30900, 'bottom': -31200,
                                               'maximized': False, 'work_area_left': 0, 'work_area_top': 0,
                                               'work_area_right': 1920, 'work_area_bottom': 1080}
        changed = True
    if changed:
        try:
            pref.write_text(json.dumps(data), encoding='utf-8')
        except OSError:
            pass


def challenge_title(title):
    return bool(re.search(r'請稍候|just a moment|attention required|cloudflare', title or '', re.I))


def media_kind(url, mime=''):
    path = urlsplit(url).path.lower()
    if path.endswith(('.vtt', '.srt', '.ass', '.ttml')) or 'text/vtt' in mime or 'ttml+xml' in mime:
        return 'subtitle'
    if path.endswith(('.m3u8', '.mpd')) or 'mpegurl' in mime or 'dash+xml' in mime:
        return 'video'
    if path.endswith(('.mp4', '.webm', '.mkv')) and not re.search(r'(?:seg(?:ment)?|chunk|fragment)[-_]?\d', path):
        return 'video'
    return None


# ---------------------------------------------------------------- 視窗控制

# ---------------------------------------------------------------- 解析結果與 token 轉送
@dataclass
class Capture:
    title: str
    sources: dict
    subtitles: dict
    headers: dict
    cookies: list
    session: object = None


def _path_match(path: str, prefix: str) -> bool:
    return path.startswith(prefix) or (len(prefix) > 8 and prefix in path)


class BrowserSession:
    """轉送播放頁發出的 token；本程式從不自行產生簽章。"""
    def __init__(self, driver, cancel, log):
        self.driver, self.cancel, self.log = driver, cancel, log
        self.tokens = {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.api_host = None
        self.token_requests = set()
        self.token_api_path = '/api/token/generate'

    def observe(self, url):
        p = urlsplit(url)
        q = parse_qs(p.query)
        if all(k in q for k in ('token', 'expires', 'token_path')):
            prefix = q['token_path'][0]
            # 2026-12 起 CDN 路徑前多了日期資料夾（/20261007/<影片ID>/…），token_path 只有 /<影片ID>/，
            # 因此「token_path 出現在路徑中」也視為相符。
            if not prefix.startswith('/') or prefix == '/' or not _path_match(p.path, prefix):
                return
            with self.lock:
                previous = self.tokens.get((p.netloc, prefix), {})
                if float(q['expires'][0]) >= float(previous.get('expires', 0)):
                    self.tokens[p.netloc, prefix] = {k: q[k][0] for k in ('token', 'expires', 'token_path')}


    def rewrite(self, url):
        p = urlsplit(url)
        start = time.monotonic()
        while True:
            check_cancel(self.cancel)
            with self.lock:
                matches = [(prefix, dict(q)) for (host, prefix), q in self.tokens.items()
                           if host == p.netloc and _path_match(p.path, prefix)]
            if not matches:
                if DEBUG:
                    self.log(f'[debug] token 無對應：{p.netloc}{p.path[:60]}；已知 {list(self.tokens)}')
                return url
            _, token = max(matches, key=lambda x: len(x[0]))
            if DEBUG:
                self.log(f'[debug] token 套用：{p.path[:60]} 剩餘 {float(token["expires"]) - time.time():.1f}s')
            if float(token['expires']) > time.time() + 2:
                query = parse_qs(p.query, keep_blank_values=True)
                query.update({k: [v] for k, v in token.items()})
                return urlunsplit(p._replace(query=urlencode(query, doseq=True)))
            if time.monotonic() - start > 45 or self.stop.is_set():
                raise RuntimeError('播放器 token 已到期。請重新下載（會從中斷處接續）。')
            time.sleep(.2)


    def start(self):
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=10)


class SessionYDL(yt_dlp.YoutubeDL):
    def __init__(self, opts, session=None):
        self.session = session
        super().__init__(opts)

    def urlopen(self, req):
        if self.session:
            if isinstance(req, str):
                req = self.session.rewrite(req)
            else:
                req.url = self.session.rewrite(req.url)
        return super().urlopen(req)

    def dl(self, name, info, subtitle=False, test=False):
        if not subtitle and not test and name != '-':
            from yt_dlp.downloader import get_suitable_downloader
            from yt_dlp.downloader.hls import HlsFD
            from .media_repair import NormalizedHlsFD
            selected = get_suitable_downloader(info, self.params, to_stdout=(name == '-'))
            if selected is HlsFD:
                downloader = NormalizedHlsFD(self, self.params)
                for hook in self._progress_hooks:
                    downloader.add_progress_hook(hook)
                copied = self._copy_infodict(info)
                if copied.get('http_headers') is None:
                    copied['http_headers'] = self._calc_headers(copied)
                return downloader.download(name, copied, subtitle)
        return super().dl(name, info, subtitle=subtitle, test=test)


# ---------------------------------------------------------------- Javrate 頁面解析
def capture_page(url, ready, cancel, log, show_requested=None):
    from . import rule_for
    rule = rule_for(url)
    if rule['strategy'] != 'token-session':
        from .sniff import capture_sniff
        return capture_sniff(url, rule, ready, cancel, log, show_requested)
    from .token_cdp import capture_token   # 純 CDP（內嵌 WebView2 或 Edge），不需要 selenium / EdgeDriver
    return capture_token(url, rule, ready, cancel, log, show_requested)


# ---------------------------------------------------------------- 來源比較
class Logger:
    def __init__(self, log):
        self.log = log

    def debug(self, msg):
        if not msg.startswith('[debug]') and not (msg.startswith('[download]') and '%' in msg):
            self.log(msg)

    info = debug
    warning = debug
    error = debug


def set_cookies(ydl, cookies):
    # 瀏覽器中沒有前導點的網域代表「只限這個主機」；預設政策仍會送到子網域，需改用嚴格比對
    policy = http.cookiejar.DefaultCookiePolicy
    ydl.cookiejar.set_policy(policy(strict_ns_domain=policy.DomainStrictNonDomain))
    for c in cookies:
        shared = c['domain'].startswith('.')
        ydl.cookiejar.set_cookie(http.cookiejar.Cookie(
            0, c['name'], c['value'], None, False, c['domain'], shared,
            shared, c.get('path') or '/', True, c.get('secure', False),
            int(c['expires']) if c.get('expires', -1) > 0 else None, False, None, None, {}))


def quality(info):
    formats = info.get('formats') or [info]
    return max(((f.get('height') or 0, f.get('width') or 0, f.get('tbr') or 0)
                for f in formats if f.get('vcodec') != 'none' and not f.get('has_drm')), default=(0, 0, 0))


def _downloadable(f, audio_ok):
    if f.get('has_drm'):
        return False
    return f.get('vcodec') != 'none' or (audio_ok and f.get('acodec') != 'none')


def _rank(info):
    return quality(info), max((f.get('abr') or f.get('tbr') or 0 for f in info.get('formats') or [info]), default=0)


def resolve(capture, cancel, log, subtitle_only=False, audio_ok=False):
    if subtitle_only and capture.subtitles:
        return {'id': 'subtitles', 'title': capture.title or 'video', 'subtitles': capture.subtitles,
                'url': next(iter(capture.subtitles.values()))[0]['url'], 'ext': 'vtt'}
    candidates = []
    for source, headers in capture.sources.items():
        check_cancel(cancel)
        try:
            with SessionYDL({'quiet': True, 'logger': Logger(log), 'noplaylist': True,
                             'socket_timeout': 20, 'http_headers': capture.headers | headers}, capture.session) as ydl:
                set_cookies(ydl, capture.cookies)
                info = ydl.extract_info(source, download=False)
                if info and info.get('_type') not in ('playlist', 'multi_video'):
                    formats = info.get('formats') or [info]
                    if any(_downloadable(f, audio_ok) for f in formats):
                        info['http_headers'] = capture.headers | headers | info.get('http_headers', {})
                        candidates.append(info)
        except yt_dlp.utils.DownloadError:
            log('一個來源無法解析，繼續檢查其他來源。')
    if not candidates:
        raise RuntimeError('未找到可下載的影片。播放器可能未提供 MP4、HLS 或 DASH 來源，或廣告尚未結束。')
    best = max(candidates, key=_rank)
    best['title'] = capture.title or best.get('title') or 'video'
    subs = best.setdefault('subtitles', {})
    existing = {t['url'] for tracks in subs.values() for t in tracks if 'url' in t}
    for lang, tracks in capture.subtitles.items():
        subs.setdefault(lang, []).extend(t for t in tracks if t['url'] not in existing)
    h, w, _ = quality(best)
    log(f'可用最高畫質：{w}×{h}' if h else '來源未標示解析度，依來源提供的格式排序。')
    log('字幕語言：' + (', '.join(subs) if subs else '未找到獨立字幕（可能是燒錄在畫面上）'))
    return best
