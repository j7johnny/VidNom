"""專用 Edge 的視窗監看器：下載與解析期間，讓本程式啟動的 Edge 完全不出現在畫面與工作列。

做法（不使用 headless，因為部分網站在 headless 下會要求且無法完成驗證）：
- 每 0.15 秒列舉本程式 Edge 程序樹的所有頂層視窗（含廣告彈窗、新視窗、首次啟動提示）。
- 隱藏模式：視窗維持「顯示中」但移到畫面外（播放器才會正常初始化與播放），
  加上 WS_EX_TOOLWINDOW（不出現在工作列 / Alt+Tab）與 WS_EX_NOACTIVATE（不搶焦點），移除 WS_EX_APPWINDOW。
- 顯示模式（只在網站要求人工驗證時）：還原原本樣式並移到畫面內。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x1, 0x4, 0x10, 0x20
OFF = -32000
TH32CS_SNAPPROCESS = 0x2

_WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsWindow.argtypes = [wintypes.HWND]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wintypes.UINT), ("flags", wintypes.UINT), ("showCmd", wintypes.UINT),
                ("ptMinPosition", wintypes.POINT), ("ptMaxPosition", wintypes.POINT), ("rcNormalPosition", wintypes.RECT)]


user32.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7   # 啟動 Edge 時使用：最小化且不啟用，不會搶焦點


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.BringWindowToTop.argtypes = [wintypes.HWND]


def _give_focus(target, current) -> None:
    """把前景還給 target。背景程序直接 SetForegroundWindow 常被系統擋下，先暫時連結目前前景視窗的輸入佇列。"""
    me = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(current, None)
    attached = fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True)
    try:
        user32.BringWindowToTop(target)
        user32.SetForegroundWindow(target)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)


def process_tree(root: int) -> set[int]:
    """root 與其所有子孫程序的 PID。"""
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    children: dict[int, list[int]] = {}
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            children.setdefault(e.th32ParentProcessID, []).append(e.th32ProcessID)
            ok = kernel32.Process32NextW(snap, ctypes.byref(e))
    finally:
        kernel32.CloseHandle(snap)
    out, stack = set(), [root]
    while stack:
        p = stack.pop()
        if p in out:
            continue
        out.add(p)
        stack.extend(children.get(p, []))
    return out


class WindowHider:
    def __init__(self, pid: int, width: int = 1100, height: int = 800):
        self.pid = pid
        self.width, self.height = width, height
        self.visible = False          # True = 人工驗證模式
        self.styles: dict[int, int] = {}
        self.stop_ev = threading.Event()
        self.pids = {pid}
        self._last_tree = 0.0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.user_fg = user32.GetForegroundWindow()   # 使用者原本在用的視窗

    def start(self) -> "WindowHider":
        self.enforce()                # 立刻處理一次，避免閃現
        self.thread.start()
        return self

    def stop(self):
        self.stop_ev.set()

    def show(self):
        """網站要求人工驗證：把視窗帶到畫面內給使用者操作。"""
        self.visible = True
        self.enforce()

    def hide(self):
        self.visible = False
        self.enforce()

    def _windows(self) -> list[int]:
        now = time.monotonic()
        if now - self._last_tree > 1.5:
            try:
                self.pids = process_tree(self.pid)
            except OSError:
                pass
            self._last_tree = now
        found = []

        @_WNDENUMPROC
        def cb(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in self.pids:
                found.append(hwnd)
            return 1
        user32.EnumWindows(cb, 0)
        return found

    def enforce(self):
        shown_one = False
        wins = self._windows()
        mine = set(wins)
        for hwnd in wins:
            iconic = bool(user32.IsIconic(hwnd))
            if not (user32.IsWindowVisible(hwnd) or iconic):
                continue   # Edge 內部的隱藏訊息視窗，不用管
            owned = user32.GetWindow(hwnd, 4) is not None
            style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            self.styles.setdefault(hwnd, style)
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            if not self.visible:
                want = (style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
                if style != want:
                    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
                    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                                        SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | 0x2)
                if iconic and not owned:
                    # 以最小化啟動的主視窗：放到畫面外後「顯示但不啟用」，播放器才會正常初始化與播放
                    wp = WINDOWPLACEMENT()
                    wp.length = ctypes.sizeof(wp)
                    wp.showCmd = SW_SHOWNOACTIVATE
                    wp.rcNormalPosition = wintypes.RECT(OFF, OFF, OFF + self.width, OFF + self.height)
                    user32.SetWindowPlacement(hwnd, ctypes.byref(wp))
                elif r.left > OFF + 1000:
                    user32.SetWindowPos(hwnd, None, OFF, OFF, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            elif not owned:
                orig = self.styles.get(hwnd, style) & ~(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
                if style != orig:
                    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, orig | WS_EX_APPWINDOW)
                if (r.left < -10000 or iconic) and not shown_one:
                    user32.ShowWindow(hwnd, 9)    # SW_RESTORE
                    user32.SetWindowPos(hwnd, None, 100, 100, self.width, self.height, SWP_NOZORDER | 0x40)
                    user32.SetForegroundWindow(hwnd)
                shown_one = True
        # 焦點保護：隱藏期間若 Edge 拿走前景，立刻還給使用者原本的視窗
        fg = user32.GetForegroundWindow()
        if fg and fg not in mine:
            self.user_fg = fg
        elif fg in mine and not self.visible and self.user_fg and user32.IsWindow(self.user_fg):
            _give_focus(self.user_fg, fg)

    def _run(self):
        t0 = time.monotonic()
        while not self.stop_ev.wait(0.02 if time.monotonic() - t0 < 5 else 0.1):   # 剛啟動時加密檢查，連一閃都不給
            try:
                self.enforce()
            except Exception:  # noqa: BLE001
                pass
