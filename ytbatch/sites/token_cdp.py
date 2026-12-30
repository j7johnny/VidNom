"""token-session 網站（Javrate）的純 CDP 實作：可在內嵌 WebView2 或 Edge 上執行，不需要 selenium / EdgeDriver。

流程與 javrate下載器 v0.2.1 相同：載入影片頁 → 背景保持正片播放 → 收集播放清單與字幕 →
下載期間持續轉送播放器發出的短效 token（本程式不自行產生簽章）。
"""
from __future__ import annotations

import base64
import json
import time
from urllib.parse import urlsplit

from .browser import BACKGROUND_PLAYER, BrowserSession, Capture, check_cancel, media_kind

KEEP = "(function(){" + BACKGROUND_PLAYER + "})();"
KEEP_ALL = ("(()=>{const run=w=>{try{w.eval(%s)}catch(e){}};run(window);"
            "for(const f of document.querySelectorAll('iframe')){try{run(f.contentWindow)}catch(e){}}})()") % json.dumps(KEEP)
DOCS = ("const docs=[document];for(const f of document.querySelectorAll('iframe')){"
        "try{if(f.contentDocument)docs.push(f.contentDocument)}catch(e){}}")
PLAYING_JS = "(()=>{" + DOCS + "return docs.some(d=>[...d.querySelectorAll('video')].some(v=>!v.paused&&!v.ended&&v.readyState>=2))})()"
DOM_JS = ("(()=>{" + DOCS + "const s=[],t=[];for(const d of docs){"
          "for(const x of d.querySelectorAll('video,audio,source')){const u=x.currentSrc||x.src;if(u)s.push(u)}"
          "for(const x of d.querySelectorAll('track')){if(x.src)t.push({url:x.src,lang:x.srclang||'und'})}}"
          "return {sources:s,tracks:t}})()")
CHALLENGE_JS = ("/請稍候|just a moment|attention required|cloudflare/i.test(document.title)"
                "||!!document.querySelector('#challenge-running, #challenge-stage, #cf-chl-widget')")


class CdpTokenSession(BrowserSession):
    """與 BrowserSession 相同的 token 比對 / 改寫邏輯，但事件來源是 CDP websocket。"""

    def __init__(self, br, cancel, log, api_host, api_path):
        super().__init__(None, cancel, log)
        self.br, self.cdp = br, None
        self.api_host, self.token_api_path = api_host, api_path or '/api/token/generate'
        self.pending = []

    def on_event(self, msg):
        m, p = msg.get('method'), msg.get('params', {})
        if m == 'Network.requestWillBeSent':
            self.observe(p['request']['url'])
        elif m == 'Network.responseReceived':
            r = p['response']
            u = urlsplit(r['url'])
            if u.hostname == self.api_host and u.path == self.token_api_path and r['status'] == 200:
                self.token_requests.add(p['requestId'])
        elif m == 'Network.loadingFinished' and p.get('requestId') in self.token_requests:
            self.token_requests.discard(p['requestId'])
            self.pending.append(p['requestId'])   # 不在事件回呼裡呼叫 CDP，留給主迴圈處理

    def drain(self):
        while self.pending:
            rid = self.pending.pop(0)
            try:
                res = self.cdp.call('Network.getResponseBody', {'requestId': rid})
                body = res['body']
                if res.get('base64Encoded'):
                    body = base64.b64decode(body).decode('utf-8')
                data = json.loads(body)
                tok = data.get('data', {})
                if not data.get('success') or not all(k in tok for k in ('token', 'expires', 'tokenPath')):
                    continue
                with self.lock:
                    for (host, prefix), old in list(self.tokens.items()):
                        if prefix == tok['tokenPath'] and float(tok['expires']) >= float(old['expires']):
                            self.tokens[host, prefix] = {'token': tok['token'], 'expires': str(tok['expires']),
                                                         'token_path': prefix}
            except (RuntimeError, ValueError, KeyError, TypeError):
                pass

    def run(self):
        try:
            last = 0.0
            while not self.stop.is_set() and not self.cancel.is_set():
                self.cdp.pump(0.25)
                self.drain()
                if time.monotonic() - last > 2:
                    try:
                        self.cdp.evaluate(KEEP_ALL)
                    except RuntimeError:
                        pass
                    last = time.monotonic()
        except Exception as exc:  # noqa: BLE001
            self.log(f'播放器監測中斷：{type(exc).__name__}: {exc}')
        finally:
            self.stop.set()
            self.br.close(self.cdp)
            try:
                self.cdp.ws.close()
            except Exception:  # noqa: BLE001
                pass


def capture_token(url, rule, ready, cancel, log, show_requested=None):
    from .backend import open_browser
    from .sniff import CDP, PAGE_TITLE_JS
    br = open_browser(rule.get('profile', 'javrate-profile'), cancel, log, ('--autoplay-policy=no-user-gesture-required',))
    sources, subtitles, req_headers = {}, {}, {}
    session = CdpTokenSession(br, cancel, log, urlsplit(url).hostname, rule.get('token_api_path'))

    def obs(msg):
        session.on_event(msg)
        m, p = msg.get('method'), msg.get('params', {})
        if m == 'Network.requestWillBeSent':
            req = p['request']
            if media_kind(req['url']):
                req_headers[req['url']] = {k: v for k, v in req.get('headers', {}).items()
                                           if k.lower() in ('referer', 'origin', 'user-agent')}
        elif m == 'Network.responseReceived':
            res = p['response']
            if res['status'] >= 400:
                return
            kind = media_kind(res['url'], res.get('mimeType', ''))
            if kind == 'video':
                sources[res['url']] = req_headers.get(res['url'], {})
                host = urlsplit(res['url']).netloc
                if any(h == host for h, _ in session.tokens):   # 已拿到帶 token 的 CDN 播放清單即可開始
                    ready.set()
            elif kind == 'subtitle':
                ext = urlsplit(res['url']).path.rsplit('.', 1)[-1].lower()
                if ext not in ('vtt', 'srt', 'ass', 'ttml'):
                    ext = 'ttml' if 'ttml' in res.get('mimeType', '') else 'vtt'
                subtitles.setdefault('und', []).append({'url': res['url'], 'ext': ext})

    cdp = CDP(br.ws_url, cancel, obs)
    session.cdp = cdp
    handed_off = False
    try:
        cdp.call('Network.enable')
        cdp.call('Page.enable')
        cdp.call('Page.addScriptToEvaluateOnNewDocument', {'source': KEEP})
        log('正在背景載入影片頁（不會顯示任何視窗）；需要人工驗證時才會跳出。')
        cdp.call('Page.navigate', {'url': url})
        start, last, deadline, verification_shown = time.monotonic(), 0.0, None, False
        while True:
            check_cancel(cancel)
            cdp.pump(0.25)
            session.drain()
            if time.monotonic() - last > 2:
                last = time.monotonic()
                if show_requested and show_requested.is_set():
                    br.show()
                    show_requested.clear()
                if cdp.evaluate(CHALLENGE_JS):
                    ready.clear()
                    deadline = None
                    br.show()
                    if not verification_shown:
                        verification_shown = True
                        log('[驗證] 網站要求人工驗證，已顯示驗證視窗；請完成驗證，之後會自動隱藏。')
                else:
                    if verification_shown and br.visible:
                        br.hide()
                        log('[驗證完成] 已重新隱藏。')
                    cdp.evaluate(KEEP_ALL)
                    if cdp.evaluate(PLAYING_JS):
                        ready.set()
            if ready.is_set() and deadline is None:
                deadline = time.monotonic() + 8
                log('正在收集播放器來源與字幕…')
            if time.monotonic() - start > 600:
                raise RuntimeError('等待播放器超過 10 分鐘，請重新下載。')
            if deadline and time.monotonic() >= deadline:
                break
        dom = cdp.evaluate(DOM_JS) or {}
        for s in dom.get('sources', []):
            if s.startswith(('http://', 'https://')) and media_kind(s) == 'video':
                sources.setdefault(s, {})
        for t in dom.get('tracks', []):
            if t['url'].startswith(('http://', 'https://')):
                subtitles.setdefault(t['lang'], []).append({'url': t['url'], 'ext': urlsplit(t['url']).path.rsplit('.', 1)[-1] or 'vtt'})
        ua = cdp.evaluate('navigator.userAgent')
        cookies = cdp.call('Network.getAllCookies')['cookies']
        title = cdp.evaluate(PAGE_TITLE_JS) or 'video'
        seen, unique = set(), {}
        for lang, tracks in subtitles.items():
            for t in tracks:
                if t['url'] not in seen:
                    seen.add(t['url'])
                    unique.setdefault(lang, []).append(t)
        if br.visible:
            br.hide()
        log('解析完成；背景播放器會在下載期間持續更新授權，完成或取消後自動關閉。')
        session.start()
        handed_off = True
        return Capture(title, sources, unique, {'User-Agent': ua, 'Referer': url}, cookies, session)
    finally:
        if not handed_off:
            br.close(cdp)
            try:
                cdp.ws.close()
            except Exception:  # noqa: BLE001
                pass
