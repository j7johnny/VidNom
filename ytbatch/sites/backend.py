"""瀏覽器後端：網站解析 / 通用嗅探所用的專用瀏覽器。

- webview2：內嵌在本程式隱形視窗裡的 WebView2（預設；從設計上就不會出現任何視窗）。
- edge：獨立的 Edge 程序＋視窗監看器（備援；WebView2 不可用時自動改用）。

兩者都提供 CDP 的 page websocket，以及 show() / hide() / visible / close()。
環境變數 UNIVDL_BROWSER=edge|webview2 可強制指定。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from urllib.request import urlopen

from .browser import EDGE_FLAGS, PROFILE_ROOT, check_cancel, edge_binary, free_port, prepare_profile


class EdgeBrowser:
    kind = "edge"

    def __init__(self, profile_name, cancel, extra_flags=()):
        self.port = free_port()
        profile = PROFILE_ROOT / profile_name
        prepare_profile(profile)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 4   # SW_SHOWNOACTIVATE：在畫面外顯示但不啟用
        self.process = subprocess.Popen([str(edge_binary()), f'--remote-debugging-port={self.port}',
                                         '--remote-debugging-address=127.0.0.1', f'--user-data-dir={profile}',
                                         *EDGE_FLAGS, *extra_flags, '--window-size=1100,800',
                                         '--window-position=-32000,-32000', 'about:blank'],
                                        startupinfo=startup, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        from .hidewin import WindowHider
        self.hider = WindowHider(self.process.pid).start()
        try:
            for _ in range(100):
                check_cancel(cancel)
                if self.process.poll() is not None:
                    raise RuntimeError('背景瀏覽器無法啟動；可能有另一個解析工作仍在使用專用瀏覽器。')
                try:
                    with urlopen(f'http://127.0.0.1:{self.port}/json/list', timeout=.5) as r:
                        page = next(p for p in json.load(r) if p['type'] == 'page')
                    break
                except (OSError, StopIteration):
                    time.sleep(.1)
            else:
                raise RuntimeError('背景瀏覽器啟動逾時。')
        except Exception:
            self.close()
            raise
        self.page_id, self.ws_url = page['id'], page['webSocketDebuggerUrl']

    @property
    def visible(self):
        return self.hider.visible

    def show(self):
        self.hider.show()

    def hide(self):
        self.hider.hide()

    def close(self, cdp=None):
        if cdp is not None:
            try:
                cdp.ws.send(json.dumps({'id': cdp.serial + 1, 'method': 'Browser.close'}))
            except Exception:  # noqa: BLE001
                pass
        self.hider.stop()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()


class WebView2Browser:
    kind = "webview2"

    def __init__(self, profile_name, cancel, log):
        from .webview2 import WebView2Host
        self.host = WebView2Host(PROFILE_ROOT / f'wv2-{profile_name}', log=log).start()
        try:
            self.page_id, self.ws_url = self.host.page_ws()
        except Exception:
            self.host.stop()
            raise

    @property
    def visible(self):
        return self.host.visible

    def show(self):
        self.host.show()

    def hide(self):
        self.host.hide()

    def close(self, cdp=None):
        self.host.stop()


def preferred() -> str:
    forced = os.environ.get('UNIVDL_BROWSER', '').lower()
    if forced in ('edge', 'webview2'):
        return forced
    from .. import core
    return core.load_settings().get('browser_backend', 'webview2')


def open_browser(profile_name, cancel, log, extra_edge_flags=()):
    """依偏好開啟專用瀏覽器；WebView2 不可用時自動改用 Edge。"""
    if preferred() == 'webview2':
        try:
            b = WebView2Browser(profile_name, cancel, log)
            log('[site] 瀏覽器：內嵌 WebView2（不會出現任何視窗）')
            return b
        except Exception as e:  # noqa: BLE001
            log(f'[site] WebView2 無法使用（{e}），改用 Edge。')
    b = EdgeBrowser(profile_name, cancel, extra_edge_flags)
    log('[site] 瀏覽器：專用 Edge（畫面外＋視窗監看）')
    return b
