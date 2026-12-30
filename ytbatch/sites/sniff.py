"""依規則嗅探網頁播放器的串流（移植並一般化自 javrate下載器 v0.2.1 的 partner_capture.py）。

以原生 CDP（websocket）操作專用瀏覽器（預設內嵌 WebView2，備援 Edge）：載入頁面 → 依規則點擊播放鍵 →
關閉彈出廣告 → 收集 m3u8 / mpd / mp4 與字幕。規則有指定正片框架網域時（JavHDPorn、BestJavPorn），
只採用該框架內的串流以排除廣告；通用嗅探則收集所有框架，交由畫質比較挑選。
"""
import base64
import json
import re
import time
from urllib.parse import urlsplit

import websocket

from .browser import Capture, challenge_title, check_cancel, media_kind


def is_thumbnail_vtt(text):
    return text.lstrip('\ufeff \r\n').startswith('WEBVTT') and bool(
        re.search(r'#xywh\s*=', text, re.I)
        or re.search(r'(?im)^\s*(?:https?://\S+|\S+)\.(?:jpg|jpeg|png|webp)(?:[?#]\S*)?\s*$', text))


class PlayerSources:
    """只把媒體歸屬到真正的影片播放服務，排除橫幅/廣告框架。"""
    def __init__(self, rule):
        self.host_re = re.compile(rule['player_frame_host']) if rule.get('player_frame_host') else None
        self.exclude_paths = set(rule.get('exclude_frame_paths') or [])
        self.ad_hosts = tuple(rule.get('ad_hosts') or ())
        self.frames = {}
        self.requests = {}
        self.responses = {}
        self.response_requests = {}

    def observe(self, msg):
        params = msg.get('params', {})
        method = msg.get('method')
        if method == 'Page.frameNavigated':
            frame = params['frame']
            self.frames[frame['id']] = (frame.get('parentId'), frame.get('url', ''))
        elif method == 'Network.requestWillBeSent':
            self.requests[params['requestId']] = {
                k: v for k, v in params['request'].get('headers', {}).items()
                if k.lower() in ('referer', 'origin', 'user-agent')}
        elif method == 'Network.responseReceived':
            response = params['response']
            kind = media_kind(response['url'], response.get('mimeType', ''))
            if kind and 200 <= response['status'] < 300:
                self.responses[response['url']] = (params.get('frameId'), kind,
                                                   self.requests.get(params['requestId'], {}))
                self.response_requests[response['url']] = params['requestId']

    def trusted(self, frame_id):
        if self.host_re is None:   # 通用嗅探：所有框架都收集
            return True
        seen = set()
        while frame_id and frame_id not in seen:
            seen.add(frame_id)
            parent, url = self.frames.get(frame_id, (None, ''))
            host = urlsplit(url).hostname or ''
            if self.host_re.search(host):
                return urlsplit(url).path not in self.exclude_paths
            if host:
                return False
            frame_id = parent
        return False

    def media(self):
        sources, subtitles = {}, {}
        for url, (frame, kind, headers) in self.responses.items():
            if not self.trusted(frame):
                continue
            host = (urlsplit(url).hostname or '').lower()
            if any(host == h or host.endswith('.' + h) for h in self.ad_hosts):
                continue   # 已知廣告網域
            if kind == 'video':
                sources[url] = headers
            else:
                ext = urlsplit(url).path.rsplit('.', 1)[-1].lower()
                if ext not in ('srt', 'vtt', 'ass', 'ttml'):
                    ext = 'vtt'
                subtitles.setdefault('und', []).append({'url': url, 'ext': ext})
        return sources, subtitles


class CDP:
    def __init__(self, url, cancel, observer):
        self.ws = websocket.create_connection(url, suppress_origin=True, timeout=.3)
        self.serial = 0
        self.cancel, self.observer = cancel, observer

    def call(self, method, params=None):
        self.serial += 1
        ident = self.serial
        self.ws.send(json.dumps({'id': ident, 'method': method, 'params': params or {}}))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            check_cancel(self.cancel)
            try:
                msg = json.loads(self.ws.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if msg.get('id') == ident:
                if 'error' in msg:
                    raise RuntimeError(f'播放器操作失敗：{method}')
                return msg.get('result', {})
            self.observer(msg)
        raise RuntimeError(f'播放器操作逾時：{method}')

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            check_cancel(self.cancel)
            try:
                self.observer(json.loads(self.ws.recv()))
            except websocket.WebSocketTimeoutException:
                pass

    def evaluate(self, expression):
        return self.call('Runtime.evaluate', {'expression': expression, 'returnByValue': True}).get('result', {}).get('value')



PAGE_TITLE_JS = r'''(() => {
  const og = document.querySelector('meta[property="og:title"], meta[name="twitter:title"]');
  const t = (og && og.content) || document.title || '';
  // 廣告腳本常把標題改成「(1) New Message!」之類的假通知
  return t.replace(/^\(\d+\)\s*/, '').replace(/^(New Message!?|新訊息)\s*/i, '').trim();
})()'''

FIND_PLAY = '''(sels => {
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 20 && r.height > 20 ? r : null; };
  for (const s of sels) { for (const e of document.querySelectorAll(s)) {
    e.scrollIntoView({block: 'center'}); const r = vis(e);
    if (r) return {x: r.x + r.width / 2, y: r.y + r.height / 2, how: s}; } }
  let best = null, area = 0;   // 找不到播放鍵：點最大的影片或 iframe（播放器常在 iframe 內）
  for (const e of document.querySelectorAll('video, iframe')) { const r = vis(e);
    if (r && r.width * r.height > area) { area = r.width * r.height; best = {x: r.x + r.width / 2, y: r.y + r.height / 2, how: e.tagName.toLowerCase()}; } }
  return best;
})'''


def capture_sniff(url, rule, ready, cancel, log, show_requested=None):
    from .backend import open_browser
    br = open_browser(rule.get('profile', 'sniff-profile'), cancel, log)
    hider = br   # show() / hide() / visible
    page = {'id': br.page_id}
    cdp = None
    try:
        tracker = PlayerSources(rule)
        cdp = CDP(br.ws_url, cancel, tracker.observe)
        cdp.call('Network.enable')
        cdp.call('Page.enable')

        log('正在背景載入播放器；只收集正片播放服務的來源。' if rule.get('player_frame_host') else '通用嗅探：正在背景載入網頁並收集影片串流…')
        cdp.call('Page.navigate', {'url': url})
        deadline = time.monotonic() + rule.get('timeout_seconds', 120)
        first_media, last_click, attempts = None, 0, 0
        selectors = json.dumps(rule.get('play_selectors') or [])
        verification_shown = False
        while time.monotonic() < deadline:
            cdp.pump(.5)
            if show_requested and show_requested.is_set():
                hider.show()
                show_requested.clear()
            sources, subtitles = tracker.media()
            if sources:
                if first_media is None:
                    first_media = time.monotonic()
                    log('已找到正片串流，正在收集畫質及字幕資訊…')
                if time.monotonic() - first_media >= rule.get('collect_seconds', 5):
                    break
                continue
            if time.monotonic() - last_click < 4:
                continue
            last_click = time.monotonic()
            title = cdp.evaluate('document.title') or ''
            if challenge_title(title):
                hider.show()
                if not verification_shown:
                    log('[驗證] 網站要求人工驗證，已顯示 Edge；請完成驗證，程式會繼續解析並重新隱藏。')
                    verification_shown = True
                deadline = max(deadline, time.monotonic() + rule.get('timeout_seconds', 120))
                continue
            if verification_shown and hider.visible:
                hider.hide()
                log('[驗證完成] 已重新隱藏 Edge。')
            if attempts < rule.get('max_play_attempts', 8):

                point = cdp.evaluate(f'{FIND_PLAY}({selectors})')
                if point:
                    attempts += 1
                    how = point.pop('how', '')
                    for action in ('mousePressed', 'mouseReleased'):
                        cdp.call('Input.dispatchMouseEvent', {'type': action, **point, 'button': 'left', 'clickCount': 1})
                    log(f'啟動播放器（{how}）：第 {attempts} 次；被廣告攔截時會重試。')
            if not rule.get('close_popups', True):
                continue
            for target in cdp.call('Target.getTargets')['targetInfos']:
                if target['type'] == 'page' and target['targetId'] != page['id']:
                    cdp.call('Target.closeTarget', {'targetId': target['targetId']})
        else:
            raise RuntimeError('未取得正片串流。播放器可能拒絕此連線或廣告尚未結束；本次不會下載廣告影片。')
        title = cdp.evaluate(PAGE_TITLE_JS) or 'video'
        ua = cdp.call('Browser.getVersion')['userAgent']
        cookies = cdp.call('Network.getAllCookies')['cookies']
        verified_subtitles = {}
        for lang, tracks in subtitles.items():
            for track in tracks:
                try:
                    body = cdp.call('Network.getResponseBody', {'requestId': tracker.response_requests[track['url']]})
                    text = body['body']
                    if body.get('base64Encoded'):
                        text = base64.b64decode(text).decode('utf-8-sig', errors='replace')
                    if is_thumbnail_vtt(text):
                        log('已排除時間軸縮圖 VTT（不是對白字幕）。')
                    else:
                        verified_subtitles.setdefault(lang, []).append(track)
                except (RuntimeError, KeyError, ValueError):
                    log('一個字幕候選來源無法確認，未列入可下載字幕。')
        log('正片來源解析完成，關閉背景瀏覽器並比較最高畫質。')
        return Capture(title, sources, verified_subtitles, {'Referer': url, 'User-Agent': ua}, cookies)
    finally:
        br.close(cdp)
        if cdp:
            try:
                cdp.ws.close()
            except Exception:  # noqa: BLE001
                pass
