"""內嵌 WebView2 宿主：把 Edge 核心嵌在本程式自己建立的隱形視窗裡。

- 視窗從建立起就是「畫面外、WS_EX_TOOLWINDOW（不進工作列 / Alt+Tab）、WS_EX_NOACTIVATE（不能被啟用）」，
  因此從頭到尾不會有任何瀏覽器視窗出現，也不會搶焦點；不需要事後隱藏。
- 網頁要開新視窗（廣告彈窗）時直接攔下（NewWindowRequested → Handled）。
- 以 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS 開啟只監聽 localhost 的 CDP，沿用既有的解析流程。
- 需要人工驗證時，把同一個視窗變成一般視窗、移到畫面內，驗證完再收回。

只用 ctypes 呼叫 COM（vtable 索引取自官方 WebView2.h 1.0.4370.26），依賴系統內建的 WebView2 執行環境
與微軟簽章的 WebView2Loader.dll。
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

from .. import core

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32")

HRESULT = ctypes.c_long
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WS_POPUP = 0x80000000
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_APPWINDOW = 0x00040000
GWL_STYLE, GWL_EXSTYLE = -16, -20
WM_SIZE, WM_CLOSE, WM_DESTROY, WM_USER = 0x0005, 0x0010, 0x0002, 0x0400
WM_APP_SHOW, WM_APP_HIDE = WM_USER + 1, WM_USER + 2
SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED, SWP_SHOWWINDOW = 0x4, 0x10, 0x20, 0x40
OFF = -32000


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR)]


user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                   wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


# ------------------------------------------------------------------ COM 小工具
def _com(ptr, index, argtypes, *args, restype=HRESULT):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(ptr, *args)


def _check(hr, what):
    if hr & 0xFFFFFFFF >= 0x80000000:
        raise OSError(f"WebView2 {what} 失敗（HRESULT 0x{hr & 0xFFFFFFFF:08X}）")


class _Handler:
    """以 ctypes 實作只有 Invoke 一個方法的 COM 回呼物件（各種 *CompletedHandler / *EventHandler）。"""

    def __init__(self, invoke_argtypes, fn):
        QI = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        REF = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
        INV = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *invoke_argtypes)

        def qi(this, riid, ppv):
            ppv[0] = this
            return 0

        def invoke(this, *a):
            try:
                fn(*a)
            except Exception:  # noqa: BLE001  回呼裡的例外不能丟回 COM
                pass
            return 0
        self._funcs = [QI(qi), REF(lambda this: 1), REF(lambda this: 1), INV(invoke)]
        self._vtbl = (ctypes.c_void_p * 4)(*[ctypes.cast(f, ctypes.c_void_p) for f in self._funcs])
        self._obj = (ctypes.c_void_p * 1)(ctypes.cast(self._vtbl, ctypes.c_void_p))
        self.ptr = ctypes.cast(self._obj, ctypes.c_void_p)


def loader_path() -> Path | None:
    return core.find_file("WebView2Loader.dll")


def runtime_version() -> str | None:
    import winreg
    key = r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, k in ((winreg.HKEY_LOCAL_MACHINE, key), (winreg.HKEY_CURRENT_USER, key.replace(r"WOW6432Node\\", ""))):
        try:
            with winreg.OpenKey(root, k) as h:
                v = winreg.QueryValueEx(h, "pv")[0]
                if v and v != "0.0.0.0":
                    return v
        except OSError:
            pass
    return None


class WebView2Host:
    def __init__(self, profile_dir: Path, width: int = 1100, height: int = 800, log=print, mute: bool = True,
                 interactive: bool = False, title: str = "嗅探瀏覽器 — 萬用影片下載器"):
        self.interactive = interactive     # True = 給使用者操作的一般視窗（互動式嗅探）；False = 隱形背景視窗
        self.title = title
        self.profile_dir = Path(profile_dir)
        self.width, self.height = width, height
        self.log = log
        self.mute = mute
        self.port = 0
        self.hwnd = None
        self.controller = None
        self.webview = None
        self.browser_pid = 0
        self.visible = False
        self.blocked_popups = 0
        self.ready = threading.Event()
        self.error: str | None = None
        self.closed = threading.Event()
        self._keep = []   # 保住 ctypes 回呼物件，避免被回收

    # ------------------------------------------------------------ 對外介面
    def start(self, timeout: float = 40) -> "WebView2Host":
        if not loader_path():
            raise RuntimeError("找不到 WebView2Loader.dll")
        if not runtime_version():
            raise RuntimeError("這台電腦沒有安裝 WebView2 執行環境")
        from .browser import free_port
        self.port = free_port()
        threading.Thread(target=self._ui_thread, daemon=True).start()
        if not self.ready.wait(timeout):
            raise RuntimeError("WebView2 啟動逾時")
        if self.error:
            raise RuntimeError(self.error)
        return self

    def page_ws(self, timeout: float = 15) -> tuple[str, str]:
        """回傳 (page targetId, webSocketDebuggerUrl)。"""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=1) as r:
                    pages = [p for p in json.load(r) if p.get("type") == "page"]
                if pages:
                    return pages[0]["id"], pages[0]["webSocketDebuggerUrl"]
            except OSError:
                pass
            time.sleep(0.2)
        raise RuntimeError("WebView2 的除錯連線沒有回應")

    def show(self, title: str = "萬用影片下載器 — 網站驗證（完成後會自動關閉）"):
        self._title = title
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_SHOW, 0, 0)

    def hide(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_HIDE, 0, 0)

    def stop(self):
        if self.hwnd and not self.closed.is_set():
            self._closing = True
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self.closed.wait(8)

    close = stop

    # ------------------------------------------------------------ UI 執行緒（WebView2 需要 STA + 訊息迴圈）
    def _ui_thread(self):
        try:
            ole32.CoInitializeEx(None, 2)   # COINIT_APARTMENTTHREADED
            self._create_window()
            self._create_webview()
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            self.ready.set()
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self.closed.set()

    def _create_window(self):
        hinst = kernel32.GetModuleHandleW(None)
        self._wndproc = WNDPROC(self._proc)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._wndproc
        cls.hInstance = hinst
        cls.lpszClassName = f"UniVDL_WebView2_{id(self)}"
        cls.hbrBackground = 6   # COLOR_WINDOW+1
        if not user32.RegisterClassW(ctypes.byref(cls)):
            raise OSError("RegisterClass 失敗")
        # 從一出生就在畫面外、不進工作列、不能被啟用；WS_VISIBLE 讓 WebView2 視為可見，播放器才會正常運作
        if self.interactive:
            self.visible = True
            self.hwnd = user32.CreateWindowExW(WS_EX_APPWINDOW, cls.lpszClassName, self.title,
                                               WS_OVERLAPPEDWINDOW | WS_VISIBLE, 140, 90, self.width, self.height,
                                               None, None, hinst, None)
        else:
            self.hwnd = user32.CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, cls.lpszClassName, "UniVDL WebView2",
                                               WS_POPUP | WS_VISIBLE, OFF, OFF, self.width, self.height,
                                               None, None, hinst, None)
        if not self.hwnd:
            raise OSError("CreateWindowEx 失敗")
        self._set_icon()

    def _set_icon(self):
        ico = core.APP_DIR / ("icon.ico" if core.FROZEN else "assets/icon.ico")
        if not ico.exists():
            return
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        for which, size in ((0, 16), (1, 32)):   # ICON_SMALL / ICON_BIG
            h = user32.LoadImageW(None, str(ico), 1, size, size, 0x10)   # IMAGE_ICON, LR_LOADFROMFILE
            if h:
                user32.SendMessageW(self.hwnd, 0x0080, which, h)       # WM_SETICON

    def _create_webview(self):
        args = [f"--remote-debugging-port={self.port}", "--remote-debugging-address=127.0.0.1",
                "--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
                "--disable-features=CalculateNativeWinOcclusion"]
        if self.mute:
            args.append("--mute-audio")
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = " ".join(args)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        loader = ctypes.WinDLL(str(loader_path()))
        create = loader.CreateCoreWebView2EnvironmentWithOptions
        create.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
        create.restype = HRESULT

        def on_env(hr, env):
            if hr or not env:
                self.error = f"建立 WebView2 環境失敗（0x{hr & 0xFFFFFFFF:08X}）"
                self.ready.set()
                return
            _com(env, 1, [], restype=ctypes.c_ulong)   # AddRef
            self._env = env
            h = _Handler([HRESULT, ctypes.c_void_p], on_controller)
            self._keep.append(h)
            _check(_com(env, 3, [wintypes.HWND, ctypes.c_void_p], self.hwnd, h.ptr), "CreateController")

        def on_controller(hr, ctl):
            if hr or not ctl:
                self.error = f"建立 WebView2 控制器失敗（0x{hr & 0xFFFFFFFF:08X}）"
                self.ready.set()
                return
            _com(ctl, 1, [], restype=ctypes.c_ulong)
            self.controller = ctl
            self._fit()
            _com(ctl, 4, [wintypes.BOOL], 1)   # put_IsVisible(TRUE)
            wv = ctypes.c_void_p()
            _check(_com(ctl, 25, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(wv)), "get_CoreWebView2")
            self.webview = wv.value
            # 擋下所有新視窗（廣告彈窗），不讓 WebView2 自己開出頂層視窗
            nh = _Handler([ctypes.c_void_p, ctypes.c_void_p], on_new_window)
            self._keep.append(nh)
            token = ctypes.c_int64()
            _com(self.webview, 44, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64)], nh.ptr, ctypes.byref(token))
            pid = wintypes.UINT()
            _com(self.webview, 37, [ctypes.POINTER(wintypes.UINT)], ctypes.byref(pid))
            self.browser_pid = pid.value
            self.ready.set()

        def on_new_window(sender, args):
            _com(args, 6, [wintypes.BOOL], 1)   # put_Handled(TRUE)
            self.blocked_popups += 1

        h = _Handler([HRESULT, ctypes.c_void_p], on_env)
        self._keep.append(h)
        _check(create(None, str(self.profile_dir), None, h.ptr), "CreateEnvironment")

    def _fit(self):
        if self.controller:
            r = wintypes.RECT()
            user32.GetClientRect(self.hwnd, ctypes.byref(r))
            _com(self.controller, 6, [wintypes.RECT], r)   # put_Bounds

    def _proc(self, hwnd, msg, wp, lp):
        if msg == WM_SIZE:
            self._fit()
            return 0
        if msg == WM_APP_SHOW:
            self.visible = True
            user32.SetWindowLongPtrW(hwnd, GWL_STYLE, WS_OVERLAPPEDWINDOW | WS_VISIBLE)
            user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, WS_EX_APPWINDOW)
            user32.SetWindowTextW(hwnd, getattr(self, "_title", "網站驗證"))
            user32.SetWindowPos(hwnd, None, 120, 80, self.width, self.height, SWP_NOZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
            user32.ShowWindow(hwnd, 5)
            user32.SetForegroundWindow(hwnd)
            return 0
        if msg == WM_APP_HIDE:
            self.visible = False
            user32.SetWindowLongPtrW(hwnd, GWL_STYLE, WS_POPUP | WS_VISIBLE)
            user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
            user32.SetWindowPos(hwnd, None, OFF, OFF, self.width, self.height,
                                SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
            return 0
        if msg == WM_CLOSE:
            if self.visible and not self.interactive:   # 使用者在驗證時按了關閉：只是收起來，不中止
                user32.PostMessageW(hwnd, WM_APP_HIDE, 0, 0)
                if not getattr(self, "_closing", False):
                    return 0
            try:
                if self.controller:
                    _com(self.controller, 24, [])   # Close
            except OSError:
                pass
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
