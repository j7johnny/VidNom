"""萬用影片下載器 — Tkinter 介面（v2）。"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
from urllib.parse import urlparse

from . import core, engine, sites

UI_FONT = "Microsoft JhengHei UI"

RE_ITEM = re.compile(r"Downloading (?:item|video) (\d+) of (\d+)")
RE_PCT = re.compile(r"^\[download\]\s+([\d.]+)%(?:.*?\bat\s+(\S+))?(?:.*?\bETA\s+(\S+))?")
RE_DEST = re.compile(r'^\[(?:download|ExtractAudio|Merger|ffmpeg)\] (?:Destination: |Merging formats into ")(.+?)"?$')
RE_ALREADY = re.compile(r"^\[download\] (.+) has already been downloaded")
RE_POST = re.compile(r"^\[(Merger|ExtractAudio|VideoRemuxer|EmbedThumbnail|Metadata|FixupM\w+|VideoConvertor|EmbedSubtitle|ffmpeg)\]")
RE_ERR_PREFIX = re.compile(r"^ERROR:\s*(ERROR:\s*)?(\[[^\]]+\]\s*)?([\w-]{6,}:\s*)?")
ACTIVE = ("準備中", "解析中", "等待驗證", "下載中", "後製中", "排隊中", "分析中")
BROWSER_ENGINES = ("site", "sniff")

SUB_MODES = {"none": "不下載字幕", "embed": "嵌入影片", "separate": "另存字幕檔", "only": "只下載字幕"}
# 網站解析（Javrate 等）的四種保存方式，與 javrate下載器 相同
SITE_SUB_MODES = {"separate": "影片與字幕分開保存", "embed": "影片字幕二合一（MKV）", "none": "只下載影片", "only": "只下載字幕"}
PRESETS = {
    "最佳畫質 MP4": dict(mode="video", v_quality="最佳", v_container="mp4", v_compat=False),
    "1080p MP4": dict(mode="video", v_quality="1080p", v_container="mp4", v_compat=False),
    "720p MP4（省空間）": dict(mode="video", v_quality="720p", v_container="mp4", v_compat=False),
    "相容性優先 MP4（H.264）": dict(mode="video", v_quality="1080p", v_container="mp4", v_compat=True),
    "最佳畫質 MKV＋字幕": dict(mode="video", v_quality="最佳", v_container="mkv", sub_mode="embed"),
    "MP3 320k": dict(mode="audio", a_format="mp3", a_quality="320 kbps"),
    "M4A 原始音質": dict(mode="audio", a_format="m4a", a_quality="最佳"),
    "只下載字幕": dict(mode="video", sub_mode="only"),
}
FILTERS = ("全部", "進行中", "等待", "完成", "失敗")


@dataclass
class Job:
    id: int
    url: str
    playlist: bool
    kind: str
    status: str = "等待中"
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    title: str = ""
    engine: str = ""
    item: str = ""
    note: str = ""
    custom_name: str = ""
    engine_pref: str = ""
    mode_pref: str = ""
    files: list = field(default_factory=list)
    out_dir: str = ""
    added: float = field(default_factory=time.time)
    media: dict | None = None      # 嗅探面板加入的媒體（網址、Referer、Cookie…）
    analysis: dict | None = None   # 「分析（不下載）」的結果：畫質、字幕語言
    quality_pref: str = ""         # 這一項指定的畫質（例如 h:720）
    proc: subprocess.Popen | None = None
    cur_engine: str = ""
    cancel: bool = False
    last_error: str = ""
    n_items: int = 0
    cur_item: int = 0
    name_used: str = ""
    log_lines: list = field(default_factory=list)
    cand: list = field(default_factory=list)

    def display_name(self) -> str:
        return self.custom_name or self.title or self.url

    def source(self) -> str:
        if self.media:
            host = (urlparse(self.media.get("page_url") or self.url).hostname or "").removeprefix("www.")
            return f"{host} · 嗅探"
        key = sites.site_of(self.url)
        if key:
            return sites.SITE_LABEL[key]
        host = (urlparse(self.url).hostname or "").lower().removeprefix("www.").removeprefix("m.")
        if any(host == h or host.endswith("." + h) for h in engine.YT_HOSTS):
            return "YouTube"
        return host or "?"

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in ("url", "playlist", "kind", "status", "title", "note", "custom_name",
                                           "engine_pref", "mode_pref", "files", "out_dir", "added", "media",
                                           "analysis", "quality_pref")}
        if self.media and self.media.get("cookies"):   # Cookie 等同登入憑證，不寫進佇列檔
            d["media"] = {k: v for k, v in self.media.items() if k != "cookies"} | {"cookies_dropped": True}
        return d


def _filter_of(status: str) -> str:
    if status in ACTIVE:
        return "進行中"
    if status == "等待中":
        return "等待"
    if status == "完成":
        return "完成"
    return "失敗"   # 失敗 / 已取消


class PlaylistDialog(tk.Toplevel):
    def __init__(self, master, url: str, kind: str, remaining: int):
        super().__init__(master)
        self.result = ("skip", False)
        self.title("偵測到播放清單")
        self.transient(master)
        self.resizable(False, False)
        what = {"playlist": "播放清單", "mixed": "播放清單中的影片", "channel": "頻道"}[kind]
        msg = f"這個連結是「{what}」：\n\n{url}\n\n"
        msg += {"mixed": "要下載整張播放清單，還是只下載這支影片？", "channel": "要下載這個頻道（頁面）的所有影片嗎？"}.get(
            kind, "要下載整張播放清單嗎？")
        if "list=RD" in url:
            msg += "\n\n⚠ 這是 YouTube 自動產生的「合輯/Mix」，數量可能非常多。"
        body = ttk.Frame(self, padding=16)
        body.pack(fill="both")
        ttk.Label(body, text=msg, wraplength=520, justify="left").pack(fill="x")
        self.apply_all = tk.BooleanVar(value=False)
        if remaining > 0:
            ttk.Checkbutton(body, text=f"之後的 {remaining} 個同類連結都套用這個選擇",
                            variable=self.apply_all).pack(anchor="w", pady=(10, 0))
        bf = ttk.Frame(body)
        bf.pack(fill="x", pady=(14, 0))
        ttk.Button(bf, text="下載整張清單" if kind != "channel" else "下載全部影片", style="Accent.TButton",
                   command=lambda: self._done("all")).pack(side="left", padx=(0, 6))
        if kind == "mixed":
            ttk.Button(bf, text="只下載這支影片", command=lambda: self._done("single")).pack(side="left")
        ttk.Button(bf, text="略過", command=lambda: self._done("skip")).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", lambda: self._done("skip"))
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.grab_set()
        self.wait_window()

    def _done(self, choice):
        self.result = (choice, self.apply_all.get())
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.s = core.load_settings()
        self.title(f"{core.APP_TITLE} v{core.APP_VERSION}")
        self.geometry(self.s.get("geometry") or "1180x820")
        self.minsize(900, 600)
        try:
            ico = core.APP_DIR / ("icon.ico" if core.FROZEN else "assets/icon.ico")
            if ico.exists():
                self.iconbitmap(str(ico))
        except tk.TclError:
            pass
        self._apply_theme(self.s.get("theme", "auto"))

        self.ui_q: queue.Queue = queue.Queue()
        self.jobs: dict[int, Job] = {}
        self.order: list[int] = []
        self.next_id = 1
        self.running = False
        self.active = 0
        self.updating = False
        self.lock = threading.Lock()
        self.log_lock = threading.Lock()
        self.browser_lock = threading.Lock()   # 專用瀏覽器設定檔一次只給一個工作用
        self.proc_lock = threading.Lock()      # 讓「檢查是否已取消＋啟動子程序」與「取消」不會交錯
        self.title_q: queue.Queue = queue.Queue()
        self.title_workers = 0
        self._ver_cache: dict = {}
        self._clip_last = ""
        self._clip_urls: list[str] = []
        self.sniffer_win = None
        self._filter = tk.StringVar(value="全部")
        self._search = tk.StringVar()

        self._build()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind_all("<Control-l>", lambda e: (self.quick.focus_set(), self.quick.select_range(0, "end")))
        self.bind("<Control-v>", self._global_paste)
        self.after(100, self._pump)
        self.after(1500, self._clip_poll)
        self._restore_queue()
        threading.Thread(target=self._startup, daemon=True).start()

    # ============================================================ 主題
    def _apply_theme(self, mode: str):
        dark = mode == "dark"
        if mode == "auto":
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                    r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                    dark = winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
            except OSError:
                dark = False
        self.dark = dark
        try:   # 視窗標題列也跟著深色/淺色（Windows 10 20H1 以上）
            import ctypes
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            val = ctypes.c_int(1 if dark else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        except Exception:  # noqa: BLE001
            pass
        try:
            import sv_ttk
            sv_ttk.set_theme("dark" if dark else "light")
        except Exception:  # noqa: BLE001  沒有主題套件時用預設外觀
            pass
        style = ttk.Style(self)
        base = (UI_FONT, 10)
        for w in ("TLabel", "TButton", "TCheckbutton", "TRadiobutton", "TLabelframe.Label", "TNotebook.Tab",
                  "TCombobox", "TEntry", "Treeview", "Treeview.Heading", "TSpinbox", "Toolbutton", "TMenubutton"):
            style.configure(w, font=base)
        style.configure("Treeview", rowheight=30)
        style.configure("Accent.TButton", font=(UI_FONT, 10, "bold"))
        style.configure("Big.TEntry", padding=8)
        style.configure("Title.TLabel", font=(UI_FONT, 15, "bold"))
        style.configure("Muted.TLabel", foreground="#8a8a8a")
        style.configure("Banner.TFrame", background="#2b5797" if dark else "#e3f0ff")
        style.configure("Banner.TLabel", background="#2b5797" if dark else "#e3f0ff",
                        foreground="#ffffff" if dark else "#0b3a75")
        self.option_add("*Font", base)
        self.colors = {"done": "#6ccb5f" if dark else "#1f7a1f", "fail": "#ff7b72" if dark else "#c62828",
                       "run": "#58a6ff" if dark else "#1565c0", "wait": "#d29922" if dark else "#a15c00"}
        if hasattr(self, "tree"):
            self._tag_colors()

    def _tag_colors(self):
        for tag, c in self.colors.items():
            self.tree.tag_configure(tag, foreground=c)
        for tag, c in (("err", self.colors["fail"]), ("ok", self.colors["done"]), ("info", self.colors["run"])):
            self.log_w.tag_configure(tag, foreground=c)

    # ============================================================ UI 建構
    def _build(self):
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=(8, 0))
        self.nb = nb
        self.tab_dl = ttk.Frame(nb, padding=(10, 8))
        self.tab_tools = ttk.Frame(nb, padding=10)
        self.tab_set = ttk.Frame(nb, padding=10)
        nb.add(self.tab_dl, text="  下載  ")
        nb.add(self.tab_tools, text="  工具與引擎  ")
        nb.add(self.tab_set, text="  設定  ")
        self._build_dl(self.tab_dl)
        self._build_tools(self.tab_tools)
        self._build_settings(self.tab_set)
        self.status = tk.StringVar(value="就緒 — 貼上網址按 Enter 即可下載；Ctrl+V 可直接把剪貼簿的連結加入佇列")
        ttk.Label(self, textvariable=self.status, anchor="w", padding=(14, 4), style="Muted.TLabel").pack(fill="x", side="bottom")
        self._tag_colors()

    def _build_dl(self, f):
        # ---- 快速下載列（單次）
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.quick = ttk.Entry(top, style="Big.TEntry", font=(UI_FONT, 11))
        self.quick.pack(side="left", fill="x", expand=True)
        self._placeholder(self.quick, "貼上影片、播放清單、Javrate／JavHDPorn／BestJavPorn 或任何網頁的網址…")
        self.quick.bind("<Return>", lambda e: self.quick_add())
        ttk.Button(top, text="⬇ 下載", style="Accent.TButton", command=self.quick_add, width=9).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="🌐 嗅探", command=lambda: self.open_sniffer(self._quick_text() or None), width=8).pack(side="left", padx=(6, 0))
        self.batch_btn = ttk.Button(top, text="批次貼上 ▾", command=self.toggle_batch, width=11)
        self.batch_btn.pack(side="left", padx=(6, 0))

        # ---- 剪貼簿偵測橫幅
        self.banner = ttk.Frame(f, style="Banner.TFrame", padding=(10, 6))
        self.banner_lbl = ttk.Label(self.banner, text="", style="Banner.TLabel")
        self.banner_lbl.pack(side="left")
        ttk.Button(self.banner, text="忽略", command=self._clip_dismiss).pack(side="right")
        ttk.Button(self.banner, text="全部加入", style="Accent.TButton", command=self._clip_add).pack(side="right", padx=6)

        # ---- 批次貼上區（預設收合）
        self.batch = ttk.Frame(f)
        self.url_text = tk.Text(self.batch, height=5, font=("Consolas", 10), undo=True, relief="flat",
                                borderwidth=1, highlightthickness=1)
        self.url_text.pack(side="left", fill="both", expand=True)
        bcol = ttk.Frame(self.batch)
        bcol.pack(side="left", fill="y", padx=(8, 0))
        ttk.Button(bcol, text="從剪貼簿貼上", command=self.paste_clip).pack(fill="x", pady=2)
        ttk.Button(bcol, text="加入佇列", style="Accent.TButton", command=self.add_urls).pack(fill="x", pady=2)
        ttk.Button(bcol, text="清空", command=lambda: self.url_text.delete("1.0", "end")).pack(fill="x", pady=2)
        ttk.Label(bcol, text="一行一個，\n雜亂文字也可以", style="Muted.TLabel", justify="center").pack(pady=4)

        # ---- 格式列（方案＋摘要；細節可展開）
        fr = ttk.Frame(f)
        fr.pack(fill="x", pady=(10, 0))
        self.fmt_anchor = fr
        ttk.Label(fr, text="格式方案").pack(side="left")
        self.v_preset = tk.StringVar(value=self.s.get("preset") or "自訂")
        cb = ttk.Combobox(fr, textvariable=self.v_preset, values=list(PRESETS) + ["自訂"], width=22, state="readonly")
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self._apply_preset())
        self.fmt_summary = ttk.Label(fr, text="", style="Muted.TLabel")
        self.fmt_summary.pack(side="left", padx=6)
        self.fmt_btn = ttk.Button(fr, text="格式細節 ▾", command=self.toggle_fmt)
        self.fmt_btn.pack(side="right")

        self.fmt = ttk.LabelFrame(f, text="格式細節（套用到之後開始的下載；可在佇列中按右鍵個別改類型 / 引擎）", padding=8)
        self._build_fmt(self.fmt)

        # ---- 輸出資料夾
        orow = ttk.Frame(f)
        orow.pack(fill="x", pady=(8, 0))
        self.out_anchor = orow
        ttk.Label(orow, text="儲存到").pack(side="left")
        self.o_out = tk.StringVar(value=self.s["out_dir"])
        ttk.Entry(orow, textvariable=self.o_out).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(orow, text="瀏覽…", command=self.pick_dir).pack(side="left")
        ttk.Button(orow, text="開啟資料夾", command=self.open_out).pack(side="left", padx=(6, 0))

        # ---- 下方：佇列＋詳細資料（可拖曳分隔）
        pw = ttk.PanedWindow(f, orient="vertical")
        pw.pack(fill="both", expand=True, pady=(10, 0))
        qf = ttk.Frame(pw)
        pw.add(qf, weight=4)
        self._build_queue(qf)
        det = ttk.Notebook(pw)
        pw.add(det, weight=1)
        self._build_details(det)
        self._update_summary()

    def _placeholder(self, entry: ttk.Entry, text: str):
        def show(_=None):
            if not entry.get():
                entry.insert(0, text)
                entry.configure(foreground="#8a8a8a")
                entry._ph = True

        def hide(_=None):
            if getattr(entry, "_ph", False):
                entry.delete(0, "end")
                entry.configure(foreground="")
                entry._ph = False
        entry.bind("<FocusIn>", hide, add="+")
        entry.bind("<FocusOut>", show, add="+")
        show()

    def _quick_text(self) -> str:
        return "" if getattr(self.quick, "_ph", False) else self.quick.get().strip()

    def _build_fmt(self, fmt):
        s = self.s
        self.v_mode = tk.StringVar(value=s["mode"])
        self.v_q = tk.StringVar(value=s["v_quality"])
        self.v_c = tk.StringVar(value=s["v_container"])
        self.v_compat = tk.BooleanVar(value=s["v_compat"])
        self.a_f = tk.StringVar(value=s["a_format"])
        self.a_q = tk.StringVar(value=s["a_quality"])
        self.o_sub = tk.StringVar(value=SUB_MODES.get(s.get("sub_mode", "none"), SUB_MODES["none"]))
        self.o_thumb = tk.BooleanVar(value=s["embed_thumb"])
        self.o_meta = tk.BooleanVar(value=s["embed_meta"])
        for v in (self.v_mode, self.v_q, self.v_c, self.v_compat, self.a_f, self.a_q, self.o_sub, self.o_thumb, self.o_meta):
            v.trace_add("write", lambda *a: self._fmt_changed())

        r1 = ttk.Frame(fmt)
        r1.pack(fill="x", pady=2)
        ttk.Radiobutton(r1, text="影片", value="video", variable=self.v_mode, command=self._mode_changed).pack(side="left")
        ttk.Label(r1, text="   畫質").pack(side="left")
        self.cb_vq = ttk.Combobox(r1, textvariable=self.v_q, values=list(engine.QUALITY_H), width=11, state="readonly")
        self.cb_vq.pack(side="left", padx=4)
        ttk.Label(r1, text="格式").pack(side="left")
        self.cb_vc = ttk.Combobox(r1, textvariable=self.v_c, values=["mp4", "mkv", "webm"], width=6, state="readonly")
        self.cb_vc.pack(side="left", padx=4)
        self.ck_compat = ttk.Checkbutton(r1, text="相容性優先（H.264+AAC）", variable=self.v_compat)
        self.ck_compat.pack(side="left", padx=8)
        r2 = ttk.Frame(fmt)
        r2.pack(fill="x", pady=2)
        ttk.Radiobutton(r2, text="音訊", value="audio", variable=self.v_mode, command=self._mode_changed).pack(side="left")
        ttk.Label(r2, text="   格式").pack(side="left")
        self.cb_af = ttk.Combobox(r2, textvariable=self.a_f, values=["mp3", "m4a", "opus", "flac", "wav", "best"],
                                  width=6, state="readonly")
        self.cb_af.pack(side="left", padx=4)
        ttk.Label(r2, text="音質").pack(side="left")
        self.cb_aq = ttk.Combobox(r2, textvariable=self.a_q, values=list(engine.AUDIO_Q), width=9, state="readonly")
        self.cb_aq.pack(side="left", padx=4)
        ttk.Label(r2, text="（best = 保留原始音訊）", style="Muted.TLabel").pack(side="left", padx=6)
        r3 = ttk.Frame(fmt)
        r3.pack(fill="x", pady=2)
        ttk.Label(r3, text="字幕").pack(side="left")
        ttk.Combobox(r3, textvariable=self.o_sub, values=list(SUB_MODES.values()), width=11,
                     state="readonly").pack(side="left", padx=4)
        ttk.Checkbutton(r3, text="嵌入封面", variable=self.o_thumb).pack(side="left", padx=(12, 0))
        ttk.Checkbutton(r3, text="嵌入標題/作者資訊", variable=self.o_meta).pack(side="left", padx=8)
        r4 = ttk.Frame(fmt)
        r4.pack(fill="x", pady=2)
        ttk.Label(r4, text="網站解析字幕（Javrate 等）").pack(side="left")
        self.o_site_sub = tk.StringVar(value=SITE_SUB_MODES.get(s.get("site_sub_mode", "separate"), SITE_SUB_MODES["separate"]))
        ttk.Combobox(r4, textvariable=self.o_site_sub, values=list(SITE_SUB_MODES.values()), width=20,
                     state="readonly").pack(side="left", padx=4)
        ttk.Label(r4, text="（沒有獨立字幕時只保存影片；燒錄在畫面上的字幕無法另存）", style="Muted.TLabel").pack(side="left", padx=6)
        self.o_site_sub.trace_add("write", lambda *a: self._fmt_changed())
        self._mode_changed()

    def _build_queue(self, qf):
        bar = ttk.Frame(qf)
        bar.pack(fill="x", pady=(0, 6))
        self.filter_btns = {}
        for name in FILTERS:
            b = ttk.Radiobutton(bar, text=name, value=name, variable=self._filter, style="Toolbutton",
                                command=self._refilter)
            b.pack(side="left", padx=(0, 2))
            self.filter_btns[name] = b
        se = ttk.Entry(bar, textvariable=self._search, width=24)
        se.pack(side="right")
        self._placeholder(se, "🔍 搜尋名稱或網址")
        self._search.trace_add("write", lambda *a: self._refilter())
        self._search_entry = se

        bf = ttk.Frame(qf)
        bf.pack(side="bottom", fill="x", pady=(6, 0))   # 先固定在底部，視窗縮小時才不會被擠掉
        self.btn_start = ttk.Button(bf, text="▶ 開始下載", style="Accent.TButton", command=self.start)
        self.btn_start.pack(side="left")
        ttk.Button(bf, text="■ 全部停止", command=self.stop_all).pack(side="left", padx=4)
        ttk.Button(bf, text="重試失敗", command=self.retry_failed).pack(side="left", padx=4)
        ttk.Button(bf, text="清除已完成", command=self.clear_done).pack(side="left", padx=4)
        self.total_pb = ttk.Progressbar(bf, length=220, mode="determinate")
        self.total_pb.pack(side="right")
        self.total_lbl = ttk.Label(bf, text="")
        self.total_lbl.pack(side="right", padx=8)

        tf = ttk.Frame(qf)
        tf.pack(fill="both", expand=True)
        cols = ("src", "name", "status", "prog", "speed", "eta", "engine", "note")
        heads = ("來源", "名稱", "狀態", "進度", "速度", "剩餘", "引擎", "備註")
        widths = (95, 300, 72, 150, 82, 62, 130, 180)
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended", height=4)
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=40, anchor="w" if c in ("name", "note", "src", "prog") else "center",
                             stretch=c in ("name", "note"))
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Button-3>", self._popup)
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_details())
        self.tree.bind("<F2>", lambda e: self.rename_sel())
        self.tree.bind("<Delete>", lambda e: self.remove_sel())
        self.tree.bind("<Control-c>", lambda e: self.copy_links())
        self.tree.bind("<Control-a>", lambda e: self.tree.selection_set(self.tree.get_children()))
        self.tree.bind("<Return>", lambda e: self.open_files())
        self.empty_hint = ttk.Label(self.tree, text="佇列是空的 — 在上方貼上網址並按 Enter，或按「批次貼上」一次加入很多個",
                                    style="Muted.TLabel")


    def _build_details(self, det):
        d = ttk.Frame(det, padding=8)
        det.add(d, text=" 詳細資料 ")
        ab = ttk.Frame(d)   # 動作按鈕放最上面，面板再小也看得到
        ab.pack(anchor="w", fill="x", pady=(0, 6))
        self.det_title = ttk.Label(d, text="（選取佇列中的項目以查看詳細資料）", font=(UI_FONT, 11, "bold"))
        self.det_title.pack(anchor="w")
        self.det_info = ttk.Label(d, text="", justify="left", style="Muted.TLabel", wraplength=1000)
        self.det_info.pack(anchor="w", pady=(2, 0), fill="x")
        self.det_btns = {}
        for key, text, cmd in (("file", "開啟檔案", self.open_files), ("folder", "開啟所在資料夾", self.open_folders),
                               ("page", "開啟網頁", self.open_pages), ("verify", "顯示驗證視窗", lambda: self._send_cmd("show")),
                               ("ready", "播放器已就緒", lambda: self._send_cmd("ready")),
                               ("analyze", "分析畫質/字幕", self.analyze_sel),
                               ("retry", "重新下載", self.redownload), ("log", "完整紀錄…", self.show_job_log)):
            b = ttk.Button(ab, text=text, command=cmd)
            b.pack(side="left", padx=(0, 6))
            self.det_btns[key] = b
        lf = ttk.Frame(det, padding=4)
        det.add(lf, text=" 全部紀錄 ")
        self.log_w = ScrolledText(lf, height=4, font=("Consolas", 9), state="disabled", wrap="none",
                                  relief="flat", borderwidth=0)
        self.log_w.pack(fill="both", expand=True)
        self._show_details()

    def _build_tools(self, f):
        ttk.Label(f, text="元件", style="Title.TLabel").pack(anchor="w")
        ttk.Label(f, text="所有工具都放在使用者資料夾中（不影響系統），可一鍵更新；每個元件都有多種更新來源，某個失敗會自動換下一個。",
                  style="Muted.TLabel", wraplength=1050).pack(anchor="w", pady=(0, 6))
        cols = ("name", "ver", "status", "desc")
        self.ttree = ttk.Treeview(f, columns=cols, show="headings", height=8, selectmode="extended")
        for c, h, w in zip(cols, ("元件", "目前版本", "狀態", "用途"), (220, 330, 120, 330)):
            self.ttree.heading(c, text=h)
            self.ttree.column(c, width=w, anchor="w")
        for key, name, _v, _u, desc in core.COMPONENTS:
            self.ttree.insert("", "end", iid=key, values=(name, "檢查中…", "", desc))
        self.ttree.pack(fill="x")
        bf = ttk.Frame(f)
        bf.pack(fill="x", pady=6)
        self.btn_upd_all = ttk.Button(bf, text="⟳ 一鍵全部更新", style="Accent.TButton",
                                      command=lambda: self.update_components(None))
        self.btn_upd_all.pack(side="left")
        ttk.Button(bf, text="更新選取", command=lambda: self.update_components(list(self.ttree.selection()) or None)).pack(side="left", padx=4)
        ttk.Button(bf, text="重新檢查版本", command=lambda: threading.Thread(target=self.refresh_versions, daemon=True).start()).pack(side="left", padx=4)
        ttk.Button(bf, text="開啟工具資料夾", command=lambda: os.startfile(core.BIN_DIR)).pack(side="left", padx=4)
        self.upd_pb = ttk.Progressbar(bf, length=200, mode="determinate")
        self.upd_pb.pack(side="right")

        ttk.Label(f, text="下載引擎順序", style="Title.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Label(f, text="由上往下嘗試，失敗自動換下一個；每個引擎只處理它支援的網址（例如三個專屬網站只走「網站解析」）。雙擊可切換啟用。",
                  style="Muted.TLabel", wraplength=1050).pack(anchor="w", pady=(0, 6))
        ef = ttk.Frame(f)
        ef.pack(fill="both", expand=True)
        self.etree = ttk.Treeview(ef, columns=("on", "name", "desc"), show="headings", height=7, selectmode="browse")
        for c, h, w, a in (("on", "啟用", 50, "center"), ("name", "引擎", 200, "w"), ("desc", "說明", 700, "w")):
            self.etree.heading(c, text=h)
            self.etree.column(c, width=w, anchor=a, stretch=c == "desc")
        self.etree.pack(side="left", fill="both", expand=True)
        self.etree.bind("<Double-1>", lambda e: self._eng_toggle())
        ec = ttk.Frame(ef)
        ec.pack(side="left", fill="y", padx=(8, 0))
        ttk.Button(ec, text="▲ 上移", command=lambda: self._eng_move(-1)).pack(fill="x", pady=2)
        ttk.Button(ec, text="▼ 下移", command=lambda: self._eng_move(1)).pack(fill="x", pady=2)
        ttk.Button(ec, text="啟用 / 停用", command=self._eng_toggle).pack(fill="x", pady=2)
        ttk.Button(ec, text="恢復預設", command=self._eng_reset).pack(fill="x", pady=2)
        self.eng_enabled = {e: self.s["engines"].get(e, True) for e in engine.ENGINES}
        self._eng_fill(engine.engine_order(self.s))

    def _build_settings(self, f):
        s = self.s
        g1 = ttk.LabelFrame(f, text="外觀與操作", padding=10)
        g1.pack(fill="x")
        r = ttk.Frame(g1)
        r.pack(anchor="w", pady=2)
        ttk.Label(r, text="主題").pack(side="left")
        self.o_theme = tk.StringVar(value={"auto": "跟隨 Windows", "light": "淺色", "dark": "深色"}[s.get("theme", "auto")])
        tc = ttk.Combobox(r, textvariable=self.o_theme, values=["跟隨 Windows", "淺色", "深色"], width=12, state="readonly")
        tc.pack(side="left", padx=6)
        tc.bind("<<ComboboxSelected>>", lambda e: (self.collect_settings(), self._apply_theme(self.s["theme"])))
        self.o_clip = tk.BooleanVar(value=s.get("clipboard_watch", True))
        ttk.Checkbutton(g1, text="偵測剪貼簿中的影片連結，並提示一鍵加入", variable=self.o_clip).pack(anchor="w", pady=2)
        self.o_autostart = tk.BooleanVar(value=s.get("auto_start", True))
        ttk.Checkbutton(g1, text="加入佇列後自動開始下載", variable=self.o_autostart).pack(anchor="w", pady=2)
        self.o_titles = tk.BooleanVar(value=s.get("fetch_titles", True))
        ttk.Checkbutton(g1, text="加入時先取得影片 / 清單標題（方便下載前改名）", variable=self.o_titles).pack(anchor="w", pady=2)
        self.o_notify = tk.BooleanVar(value=s.get("notify", True))
        ttk.Checkbutton(g1, text="全部下載完成或需要人工驗證時，閃爍工作列並發出提示音", variable=self.o_notify).pack(anchor="w", pady=2)
        self.o_open_done = tk.BooleanVar(value=s.get("open_when_done", False))
        ttk.Checkbutton(g1, text="全部完成後自動開啟儲存資料夾", variable=self.o_open_done).pack(anchor="w", pady=2)

        g2 = ttk.LabelFrame(f, text="下載", padding=10)
        g2.pack(fill="x", pady=10)
        r = ttk.Frame(g2)
        r.pack(anchor="w", pady=2)
        ttk.Label(r, text="同時下載").pack(side="left")
        self.o_conc = tk.IntVar(value=s["concurrency"])
        ttk.Spinbox(r, from_=1, to=6, textvariable=self.o_conc, width=4, state="readonly").pack(side="left", padx=6)
        ttk.Label(r, text="個　　速度上限").pack(side="left")
        self.o_rate = tk.IntVar(value=s.get("rate_limit", 0))
        ttk.Spinbox(r, from_=0, to=100000, increment=500, textvariable=self.o_rate, width=8).pack(side="left", padx=6)
        ttk.Label(r, text="KB/s（0 = 不限）").pack(side="left")
        r = ttk.Frame(g2)
        r.pack(anchor="w", pady=(4, 2))
        ttk.Label(r, text="網站解析 / 嗅探用的瀏覽器").pack(side="left")
        self.o_backend = tk.StringVar(value={"webview2": "內嵌 WebView2（建議，全程不顯示視窗）", "edge": "獨立 Edge（備援）"}[s.get("browser_backend", "webview2")])
        ttk.Combobox(r, textvariable=self.o_backend, width=30, state="readonly",
                     values=["內嵌 WebView2（建議，全程不顯示視窗）", "獨立 Edge（備援）"]).pack(side="left", padx=6)
        ttk.Label(g2, text="使用專用瀏覽器的工作（網站解析、通用嗅探）一次只會進行一個，其餘會排隊；WebView2 不可用時會自動改用 Edge。",
                  style="Muted.TLabel").pack(anchor="w")
        r = ttk.Frame(g2)
        r.pack(anchor="w", pady=4)
        ttk.Label(r, text="字幕語言（yt-dlp）").pack(side="left")
        self.o_langs = tk.StringVar(value=s["sub_langs"])
        ttk.Entry(r, textvariable=self.o_langs, width=30).pack(side="left", padx=6)
        r = ttk.Frame(g2)
        r.pack(anchor="w", pady=2)
        ttk.Label(r, text="Cookies 來源（會員 / 年齡限制影片）").pack(side="left")
        self.o_cookies = tk.StringVar(value=s["cookies"])
        ttk.Combobox(r, textvariable=self.o_cookies, width=10, state="readonly",
                     values=["不使用", "chrome", "edge", "firefox", "brave", "opera", "vivaldi"]).pack(side="left", padx=6)

        g3 = ttk.LabelFrame(f, text="更新", padding=10)
        g3.pack(fill="x")
        self.o_auto = tk.BooleanVar(value=s["auto_update"])
        ttk.Checkbutton(g3, text="啟動時自動更新 yt-dlp（每天最多一次）",
                        variable=self.o_auto).pack(anchor="w")
        r = ttk.Frame(g3)
        r.pack(anchor="w", pady=4)
        ttk.Label(r, text="yt-dlp 更新頻道").pack(side="left")
        self.o_channel = tk.StringVar(value=s["channel"])
        ttk.Combobox(r, textvariable=self.o_channel, values=["stable", "nightly"], width=10, state="readonly").pack(side="left", padx=6)
        ttk.Label(r, text="（穩定版尚未修復某網站時可改用 nightly）", style="Muted.TLabel").pack(side="left")

        g4 = ttk.Frame(f)
        g4.pack(fill="x", pady=10)
        ttk.Label(g4, text=f"資料位置：{core.DATA_DIR}", style="Muted.TLabel").pack(side="left")
        ttk.Button(g4, text="開啟紀錄資料夾", command=lambda: os.startfile(core.LOG_DIR)).pack(side="right")
        ttk.Button(g4, text="清除專用瀏覽器資料", command=self._clear_browser).pack(side="right", padx=6)
        for v in (self.o_clip, self.o_autostart, self.o_titles, self.o_notify, self.o_open_done, self.o_conc, self.o_backend,
                  self.o_rate, self.o_langs, self.o_cookies, self.o_auto, self.o_channel):
            v.trace_add("write", lambda *a: self.after_idle(self.collect_settings))

    # ---- 展開/收合
    def toggle_batch(self):
        if self.batch.winfo_ismapped():
            self.batch.pack_forget()
            self.batch_btn.configure(text="批次貼上 ▾")
        else:
            self.batch.pack(fill="x", pady=(8, 0), after=self.banner if self.banner.winfo_ismapped() else self.quick.master)
            self.batch_btn.configure(text="批次貼上 ▴")
            self.url_text.focus_set()

    def toggle_fmt(self):
        if self.fmt.winfo_ismapped():
            self.fmt.pack_forget()
            self.fmt_btn.configure(text="格式細節 ▾")
        else:
            self.fmt.pack(fill="x", pady=(6, 0), after=self.fmt_anchor)
            self.fmt_btn.configure(text="格式細節 ▴")

    def _apply_preset(self):
        p = PRESETS.get(self.v_preset.get())
        if not p:
            return
        self._applying = True
        try:
            if "mode" in p:
                self.v_mode.set(p["mode"])
            for k, var in (("v_quality", self.v_q), ("v_container", self.v_c), ("v_compat", self.v_compat),
                           ("a_format", self.a_f), ("a_quality", self.a_q)):
                if k in p:
                    var.set(p[k])
            self.o_sub.set(SUB_MODES[p.get("sub_mode", "none")])
        finally:
            self._applying = False
        self._mode_changed()
        self._update_summary()
        self.collect_settings()

    def _fmt_changed(self):
        if not getattr(self, "_applying", False) and hasattr(self, "fmt_summary"):
            self.v_preset.set("自訂")
        if hasattr(self, "fmt_summary"):
            self._update_summary()

    def _update_summary(self):
        if self.v_mode.get() == "video":
            t = f"影片 · {self.v_q.get()} · {self.v_c.get().upper()}" + (" · H.264" if self.v_compat.get() else "")
        else:
            t = f"音訊 · {self.a_f.get().upper()} · {self.a_q.get()}"
        sub = self._sub_mode()
        if sub != "none":
            t += f" · 字幕：{SUB_MODES[sub]}"
        if hasattr(self, "o_site_sub"):
            t += f" · 網站字幕：{self.o_site_sub.get()}"
        self.fmt_summary.configure(text=t)

    def _sub_mode(self) -> str:
        return next((k for k, v in SUB_MODES.items() if v == self.o_sub.get()), "none")

    # ---- 引擎順序編輯
    def _eng_fill(self, order, select=None):
        self.etree.delete(*self.etree.get_children())
        for e in order:
            label, desc = engine.ENGINES[e]
            self.etree.insert("", "end", iid=e, values=("✔" if self.eng_enabled.get(e, True) else "✘", label, desc))
        if select:
            self.etree.selection_set(select)
            self.etree.see(select)

    def _eng_move(self, d):
        sel = self.etree.selection()
        if not sel:
            return
        e = sel[0]
        order = list(self.etree.get_children())
        i = order.index(e)
        j = max(0, min(len(order) - 1, i + d))
        order.insert(j, order.pop(i))
        self._eng_fill(order, e)
        self.collect_settings()

    def _eng_toggle(self):
        sel = self.etree.selection()
        if not sel:
            return
        e = sel[0]
        self.eng_enabled[e] = not self.eng_enabled.get(e, True)
        self._eng_fill(list(self.etree.get_children()), e)
        self.collect_settings()

    def _eng_reset(self):
        self.eng_enabled = {e: True for e in engine.ENGINES}
        self._eng_fill(engine.DEFAULT_ORDER)
        self.collect_settings()

    # ============================================================ 共用工具
    def ui(self, fn, *a):
        self.ui_q.put((fn, a))

    def _pump(self):
        try:
            for _ in range(500):
                fn, a = self.ui_q.get_nowait()
                fn(*a)
        except queue.Empty:
            pass
        self._pump_id = self.after(80, self._pump)

    def destroy(self):
        for attr in ("_pump_id", "_clip_id"):
            try:
                self.after_cancel(getattr(self, attr))
            except (AttributeError, tk.TclError):
                pass
        super().destroy()

    def log(self, msg: str, tag: str | None = None):
        msg = msg.rstrip()
        try:
            with self.log_lock, open(core.LOG_DIR / time.strftime("%Y%m%d.log"), "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%H:%M:%S ") + msg + "\n")
        except OSError:
            pass
        if msg.startswith("[#") and "] [debug]" in msg:
            return   # 除錯細節只寫進紀錄檔與單項紀錄

        def _w():
            self.log_w.configure(state="normal")
            self.log_w.insert("end", msg + "\n", tag or ())
            if int(self.log_w.index("end-1c").split(".")[0]) > 6000:
                self.log_w.delete("1.0", "1000.0")
            self.log_w.see("end")
            self.log_w.configure(state="disabled")
        self.ui(_w)

    def _mode_changed(self):
        v = self.v_mode.get() == "video"
        for w in (self.cb_vq, self.cb_vc):
            w.configure(state="readonly" if v else "disabled")
        self.ck_compat.configure(state="normal" if v else "disabled")
        for w in (self.cb_af, self.cb_aq):
            w.configure(state="disabled" if v else "readonly")

    def collect_settings(self) -> dict:
        s = self.s
        theme = {"跟隨 Windows": "auto", "淺色": "light", "深色": "dark"}.get(self.o_theme.get(), "auto")
        try:
            rate = max(0, int(self.o_rate.get() or 0))
        except (tk.TclError, ValueError):
            rate = 0
        s.update(
            mode=self.v_mode.get(), v_quality=self.v_q.get(), v_container=self.v_c.get(),
            v_compat=self.v_compat.get(), a_format=self.a_f.get(), a_quality=self.a_q.get(),
            embed_thumb=self.o_thumb.get(), embed_meta=self.o_meta.get(), sub_mode=self._sub_mode(),
            site_sub_mode=next((k for k, v in SITE_SUB_MODES.items() if v == self.o_site_sub.get()), "separate"),
            subs=self._sub_mode() != "none", sub_langs=self.o_langs.get().strip(), cookies=self.o_cookies.get(),
            out_dir=self.o_out.get().strip(), concurrency=int(self.o_conc.get() or 1), rate_limit=rate,
            engines=dict(self.eng_enabled), engine_order=list(self.etree.get_children()),
            channel=self.o_channel.get(), auto_update=self.o_auto.get(), fetch_titles=self.o_titles.get(),
            theme=theme, clipboard_watch=self.o_clip.get(), notify=self.o_notify.get(),
            open_when_done=self.o_open_done.get(), auto_start=self.o_autostart.get(), preset=self.v_preset.get(),
            browser_backend="edge" if self.o_backend.get().startswith("獨立") else "webview2",
        )
        core.save_settings(s)
        return json.loads(json.dumps(s))

    def pick_dir(self):
        d = filedialog.askdirectory(initialdir=self.o_out.get() or str(Path.home()))
        if d:
            self.o_out.set(os.path.normpath(d))
            self.collect_settings()

    def open_out(self):
        p = Path(self.o_out.get())
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(p)

    def paste_clip(self):
        try:
            t = self.clipboard_get()
        except tk.TclError:
            return
        cur = self.url_text.get("1.0", "end").strip()
        self.url_text.insert("end", ("\n" if cur else "") + t.strip() + "\n")

    def _notify(self, sound=True):
        if not self.s.get("notify", True):
            return
        try:
            import ctypes
            import winsound

            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.c_void_p), ("dwFlags", ctypes.c_uint),
                            ("uCount", ctypes.c_uint), ("dwTimeout", ctypes.c_uint)]
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x3 | 0xC, 5, 0)   # 閃爍直到視窗取得焦點
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(fi))
            if sound:
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:  # noqa: BLE001
            pass

    def _clear_browser(self):
        if any(j.status in ACTIVE for j in self.jobs.values()):
            messagebox.showwarning(core.APP_TITLE, "有下載進行中，請先停止再清除。")
            return
        if messagebox.askyesno(core.APP_TITLE, "要清除專用瀏覽器的 Cookie、網站驗證與快取嗎？\n（之後解析網站可能需要重新驗證；不影響你自己的 Edge）"):
            import shutil
            shutil.rmtree(core.DATA_DIR / "browser", ignore_errors=True)
            self.status.set("已清除專用瀏覽器資料")

    # ============================================================ 加入佇列
    def quick_add(self):
        text = self._quick_text()
        if not text:
            try:
                text = self.clipboard_get()
            except tk.TclError:
                text = ""
        if self._add_text(text):
            self.quick.delete(0, "end")
            self.quick.focus_set()

    def add_urls(self):
        if self._add_text(self.url_text.get("1.0", "end")):
            self.url_text.delete("1.0", "end")

    def _global_paste(self, e):
        w = self.focus_get()
        if isinstance(w, (tk.Entry, ttk.Entry, tk.Text, ttk.Combobox, ttk.Spinbox)):
            return None   # 輸入框內照常貼上
        try:
            self._add_text(self.clipboard_get())
        except tk.TclError:
            pass
        return "break"

    def _add_text(self, text: str) -> bool:
        urls = engine.extract_urls(text or "")
        if not urls:
            self.status.set("沒有找到任何 http(s) 連結")
            return False
        existing = {(j.url, j.playlist) for j in self.jobs.values() if j.status != "完成"}
        kinds = [engine.classify(u)[0] for u in urls]
        remembered: dict[str, str] = {}
        added = skipped = 0
        for i, (u, kind) in enumerate(zip(urls, kinds)):
            if kind == "video" or sites.site_of(u):
                todo = [(u, False)]
            else:
                choice = remembered.get(kind)
                if not choice:
                    rest = sum(1 for k in kinds[i + 1:] if k == kind)
                    choice, apply_all = PlaylistDialog(self, u, kind, rest).result
                    if apply_all:
                        remembered[kind] = choice
                if choice == "all":
                    todo = [(u, True)]
                elif choice == "single":
                    todo = [(engine.strip_playlist(u), False)]
                else:
                    todo = []
                    skipped += 1
            for url, pl in todo:
                if (url, pl) in existing:
                    continue
                existing.add((url, pl))
                j = self._add_job(url, pl, kind)
                if self.o_titles.get() and not sites.site_of(url):
                    self._queue_title(j)
                added += 1
        self._clip_last_added = set(urls)
        self.status.set(f"已加入 {added} 個項目" + (f"，略過 {skipped} 個" if skipped else "") +
                        ("（佇列中已有的不會重複加入）" if added < len(urls) - skipped else ""))
        self._refilter()
        self._save_queue()
        if added and self.o_autostart.get() and not self.running:
            self.start()
        return True

    # ---- 剪貼簿偵測
    def _clip_poll(self):
        try:
            if self.s.get("clipboard_watch", True) and self.focus_displayof() is not None:
                txt = self.clipboard_get()
                if txt != self._clip_last:
                    self._clip_last = txt
                    known = {j.url for j in self.jobs.values()} | getattr(self, "_clip_last_added", set())
                    urls = [u for u in engine.extract_urls(txt) if u not in known]
                    if urls and txt.strip() != self._quick_text():
                        self._clip_urls = urls
                        first = urls[0] if len(urls[0]) < 70 else urls[0][:67] + "…"
                        self.banner_lbl.configure(text=f"📋 剪貼簿中有 {len(urls)} 個連結：{first}")
                        if not self.banner.winfo_ismapped():
                            self.banner.pack(fill="x", pady=(8, 0), after=self.quick.master)
        except tk.TclError:
            pass
        self._clip_id = self.after(1200, self._clip_poll)

    def _clip_add(self):
        self.banner.pack_forget()
        self._add_text("\n".join(self._clip_urls))

    def _clip_dismiss(self):
        self.banner.pack_forget()

    # ============================================================ 佇列顯示
    def _add_job(self, url, playlist, kind, **kw) -> Job:
        j = Job(self.next_id, url, playlist, kind, **kw)
        self.next_id += 1
        self.jobs[j.id] = j
        self.order.append(j.id)
        self.tree.insert("", "end", iid=str(j.id))
        self._render(j)
        return j

    @staticmethod
    def _bar(p: float) -> str:
        n = int(round(p / 10))
        return "▰" * n + "▱" * (10 - n) + f" {p:4.0f}%"

    def _render(self, j: Job):
        if not self.tree.exists(str(j.id)):
            return
        src = j.source()
        if j.playlist:
            src += " · " + ("頻道" if j.kind == "channel" else "清單")
        if j.mode_pref:
            src += " · " + ("影" if j.mode_pref == "video" else "音")
        if j.quality_pref:
            src += f" · {j.quality_pref.removeprefix('h:')}p"
        prog = self._bar(j.progress)
        if j.item:
            prog += f" ({j.item})"
        eng = j.engine or ("直接下載" if j.media else ("指定：" + engine.ENGINE_LABEL[j.engine_pref] if j.engine_pref else ""))
        name = ("✎ " if j.custom_name else "") + j.display_name()
        tag = {"完成": "done", "失敗": "fail", "下載中": "run", "後製中": "run", "解析中": "run",
               "等待驗證": "wait", "排隊中": "wait"}.get(j.status, "")
        self.tree.item(str(j.id), values=(src, name, j.status, prog, j.speed, j.eta, eng, j.note),
                       tags=(tag,) if tag else ())
        sel = self.tree.selection()
        if len(sel) == 1 and sel[0] == str(j.id):
            self._show_details()

    def _visible(self, j: Job) -> bool:
        f = self._filter.get()
        if f != "全部" and _filter_of(j.status) != f:
            return False
        q = "" if getattr(self._search_entry, "_ph", False) else self._search.get().strip().lower()
        return not q or q in j.display_name().lower() or q in j.url.lower()

    def _refilter(self):
        """依篩選與搜尋重新排列佇列（被篩掉的項目暫時從清單移開）。"""
        if not hasattr(self, "tree"):
            return
        for idx, jid in enumerate(self.order):
            iid = str(jid)
            j = self.jobs.get(jid)
            if not j:
                continue
            if self._visible(j):
                if not self.tree.exists(iid):
                    self.tree.insert("", "end", iid=iid)
                self.tree.move(iid, "", idx)
                self._render(j)
            elif self.tree.exists(iid):
                self.tree.detach(iid)
        self._update_total()

    def _update_total(self):
        js = list(self.jobs.values())
        counts = {k: 0 for k in FILTERS}
        for j in js:
            counts[_filter_of(j.status)] += 1
        counts["全部"] = len(js)
        for k, b in self.filter_btns.items():
            b.configure(text=f"{k} {counts[k]}" if counts[k] else k)
        if not js:
            self.total_pb["value"] = 0
            self.total_lbl.configure(text="")
            self.empty_hint.place(relx=0.5, rely=0.45, anchor="center")
            return
        self.empty_hint.place_forget()
        self.total_pb["value"] = sum(j.progress for j in js) / len(js)
        self.total_lbl.configure(text=f"完成 {counts['完成']} · 失敗 {counts['失敗']} · 共 {len(js)}")

    def _sel_jobs(self) -> list[Job]:
        return [self.jobs[int(i)] for i in self.tree.selection() if int(i) in self.jobs]

    def _show_details(self):
        if not hasattr(self, "det_title"):
            return
        js = self._sel_jobs()
        if len(js) != 1:
            self.det_title.configure(text="（選取佇列中的一個項目以查看詳細資料）" if not js else f"已選取 {len(js)} 個項目")
            self.det_info.configure(text="右鍵可批次改名、指定引擎、改下載類型、重新下載或移除。" if js else "")
            for b in self.det_btns.values():
                b.configure(state="disabled")
            return
        j = js[0]
        files = self._existing_files(j)
        self.det_title.configure(text=j.display_name())
        info = [f"網址：{j.url}", f"狀態：{j.status}" + (f"（{j.note}）" if j.note else "")]
        if j.engine:
            info.append(f"引擎：{j.engine}")
        if files:
            info.append("檔案：" + "；".join(str(f) for f in files[:3]) + (" …" if len(files) > 3 else ""))
        if j.analysis:
            a = j.analysis
            hs = "、".join(f"{h}p" for h in a.get("heights", [])) or "未標示"
            subs = "、".join(f"{k}（{v} 條）" for k, v in (a.get("subtitles") or {}).items()) or "沒有獨立字幕"
            info.append(f"分析結果：可用畫質 {hs}；字幕 {subs}" + (f"；時長 {int(a['duration'] // 60)} 分" if a.get("duration") else ""))
        if j.last_error and j.status != "完成":
            info.append(f"最後錯誤：{self._short_err(j.last_error)}")
        self.det_info.configure(text="\n".join(info))
        browser_job = j.cur_engine in BROWSER_ENGINES and j.status in ACTIVE
        st = {"file": bool(files), "folder": bool(files), "page": True, "verify": browser_job,
              "ready": browser_job and sites.rule_for(j.url)["strategy"] == "token-session",
              "retry": j.status not in ACTIVE, "log": True, "analyze": j.status not in ACTIVE}
        for k, b in self.det_btns.items():
            b.configure(state="normal" if st[k] else "disabled")

    # ---- 佇列操作
    def _cancel_job(self, j: Job):
        with self.proc_lock:
            j.cancel = True
            proc = j.proc
        if proc:
            core.kill_tree(proc)

    def _popen(self, j: Job, cmd: list[str], **kw) -> subprocess.Popen | None:
        """啟動工作的子程序；工作已取消時不啟動並回傳 None。"""
        with self.proc_lock:
            if j.cancel:
                return None
            j.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      env=core.tool_env(), creationflags=core.CREATE_NO_WINDOW, **kw)
            return j.proc

    def _acquire_browser(self, j: Job) -> bool:
        """等待專用瀏覽器。回傳 True 才持有鎖；工作被取消時一定不會留著鎖。"""
        while not j.cancel:
            if self.browser_lock.acquire(timeout=0.5):
                if not j.cancel:
                    return True
                self.browser_lock.release()
        return False

    def _remove_job(self, j: Job):
        if j.status in ACTIVE:
            self._cancel_job(j)
        self.jobs.pop(j.id, None)
        if j.id in self.order:
            self.order.remove(j.id)
        if self.tree.exists(str(j.id)):
            self.tree.delete(str(j.id))

    def remove_sel(self):
        for j in self._sel_jobs():
            self._remove_job(j)
        self._refilter()
        self._save_queue()

    def clear_done(self):
        for j in [j for j in self.jobs.values() if j.status == "完成"]:
            self._remove_job(j)
        self._refilter()
        self._save_queue()

    def _reset(self, j: Job):
        j.status, j.progress, j.cancel, j.speed, j.eta, j.item = "等待中", 0, False, "", "", ""
        j.n_items = j.cur_item = 0
        j.engine = j.note = ""
        self._render(j)

    def retry_failed(self):
        for j in self.jobs.values():
            if j.status in ("失敗", "已取消"):
                self._reset(j)
        self._refilter()
        if not self.running:
            self.start()

    # ---- 標題取得
    def _queue_title(self, j: Job):
        self.title_q.put(j.id)
        if self.title_workers < 2:
            self.title_workers += 1
            threading.Thread(target=self._title_worker, daemon=True).start()

    def _title_worker(self):
        try:
            while True:
                try:
                    jid = self.title_q.get(timeout=1)
                except queue.Empty:
                    return
                j = self.jobs.get(jid)
                if not j or j.title:
                    continue
                exe = core.find_file("yt-dlp.exe")
                cmd = [str(exe)] if exe else core.self_cmd() + ["--engine", "yt-dlp"]
                cmd += (["--flat-playlist", "-I", "1", "--print", "%(playlist_title)s"] if j.playlist
                        else ["--no-playlist", "--skip-download", "--print", "%(title)s"])
                ck = self.s.get("cookies")
                if ck and ck != "不使用":
                    cmd += ["--cookies-from-browser", ck]
                rc, out = core.run_capture(cmd + ["--no-warnings", "--encoding", "utf-8", "--", j.url], timeout=60)
                lines = [l.strip() for l in out.splitlines() if l.strip() and not l.startswith(("ERROR", "WARNING"))]
                if rc == 0 and lines and lines[0] != "NA" and not j.title:
                    j.title = lines[0]
                    self._refresh(j)
                    self.ui(self._save_queue)
        finally:
            self.title_workers -= 1

    # ---- 右鍵選單
    def _popup(self, ev):
        iid = self.tree.identify_row(ev.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        self.tree.focus(iid)
        js = self._sel_jobs()
        if not js:
            return
        one = len(js) == 1
        has_files = any(self._existing_files(j) for j in js)
        browser_job = one and js[0].cur_engine in BROWSER_ENGINES and js[0].status in ACTIVE
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="重新命名…  (F2)", command=self.rename_sel, state="normal" if one else "disabled")
        if any(j.custom_name for j in js):
            m.add_command(label="還原為原始名稱", command=self.clear_custom_name)
        m.add_separator()
        m.add_command(label="在瀏覽器開啟網頁", command=self.open_pages)
        m.add_command(label="用嗅探瀏覽器開啟這個網頁…", state="normal" if one else "disabled",
                      command=lambda: self.open_sniffer((js[0].media or {}).get("page_url") or js[0].url))
        m.add_command(label="複製連結  (Ctrl+C)", command=self.copy_links)
        m.add_command(label="複製名稱", command=lambda: self._copy("\n".join(j.display_name() for j in js)))
        m.add_separator()
        m.add_command(label="開啟檔案  (Enter)", command=self.open_files, state="normal" if has_files else "disabled")
        m.add_command(label="開啟所在資料夾", command=self.open_folders, state="normal" if has_files else "disabled")
        if browser_job:
            m.add_separator()
            m.add_command(label="顯示驗證視窗", command=lambda: self._send_cmd("show"))
            if sites.rule_for(js[0].url)["strategy"] == "token-session":
                m.add_command(label="播放器已就緒（開始收集來源）", command=lambda: self._send_cmd("ready"))
        m.add_separator()
        em = tk.Menu(m, tearoff=0)
        cur = js[0].engine_pref if all(j.engine_pref == js[0].engine_pref for j in js) else None
        self._pref_var = tk.StringVar(value=cur if cur is not None else "?")
        em.add_radiobutton(label="自動（依引擎順序，失敗換下一個）", value="", variable=self._pref_var,
                           command=lambda: self._set_pref(""))
        em.add_separator()
        for e in engine.engine_order(self.s):
            ok = all(engine.supports(e, j.url) for j in js)
            em.add_radiobutton(label=engine.ENGINE_LABEL[e] + "（只用這個）", value=e, variable=self._pref_var,
                               command=lambda e=e: self._set_pref(e), state="normal" if ok else "disabled")
        m.add_cascade(label="指定引擎", menu=em)
        mm = tk.Menu(m, tearoff=0)
        curm = js[0].mode_pref if all(j.mode_pref == js[0].mode_pref for j in js) else None
        self._mode_var = tk.StringVar(value=curm if curm is not None else "?")
        for val, lab in (("", "依統一格式設定"), ("video", "影片"), ("audio", "音樂 / 音訊")):
            mm.add_radiobutton(label=lab, value=val, variable=self._mode_var, command=lambda v=val: self._set_mode(v))
        m.add_cascade(label="下載類型", menu=mm)
        m.add_command(label="分析（不下載）：列出畫質與字幕", command=self.analyze_sel,
                      state="normal" if any(j.status not in ACTIVE for j in js) else "disabled")
        heights = sorted({h for j in js for h in ((j.analysis or {}).get("heights") or [])}, reverse=True)
        if heights:
            qm = tk.Menu(m, tearoff=0)
            curq = js[0].quality_pref if all(j.quality_pref == js[0].quality_pref for j in js) else None
            self._q_var = tk.StringVar(value=curq if curq is not None else "?")
            qm.add_radiobutton(label="依統一格式設定", value="", variable=self._q_var, command=lambda: self._set_quality(""))
            for h in heights:
                qm.add_radiobutton(label=f"{h}p", value=f"h:{h}", variable=self._q_var,
                                   command=lambda h=h: self._set_quality(f"h:{h}"))
            m.add_cascade(label="下載畫質（依分析結果）", menu=qm)
        m.add_separator()
        m.add_command(label="優先下載（移到最前並開始）", command=self.download_now)
        m.add_command(label="重新下載", command=self.redownload)
        m.add_command(label="停止此項", command=self.stop_sel,
                      state="normal" if any(j.status in ACTIVE for j in js) else "disabled")
        m.add_command(label="上移", command=lambda: self.move_sel(-1))
        m.add_command(label="下移", command=lambda: self.move_sel(1))
        m.add_separator()
        m.add_command(label="查看此項紀錄…", command=self.show_job_log, state="normal" if one else "disabled")
        m.add_command(label="複製錯誤訊息", command=lambda: self._copy("\n".join(j.last_error for j in js if j.last_error)),
                      state="normal" if any(j.last_error for j in js) else "disabled")
        m.add_separator()
        m.add_command(label="從佇列移除  (Del)", command=self.remove_sel)
        try:
            m.tk_popup(ev.x_root, ev.y_root)
        finally:
            m.grab_release()

    def _send_cmd(self, cmd: str):
        for j in self._sel_jobs():
            if j.proc and j.proc.stdin and j.cur_engine in BROWSER_ENGINES:
                try:
                    j.proc.stdin.write((cmd + "\n").encode())
                    j.proc.stdin.flush()
                    self.status.set({"show": "已要求顯示驗證視窗", "ready": "已通知播放器就緒"}[cmd])
                except OSError:
                    pass

    def _copy(self, text: str):
        self.clipboard_clear()
        self.clipboard_append(text)
        self._clip_last = text   # 自己複製的不要再提示
        self.status.set("已複製到剪貼簿")

    def copy_links(self):
        js = self._sel_jobs()
        if js:
            self._copy("\n".join(j.url for j in js))

    def open_pages(self):
        for j in self._sel_jobs()[:10]:
            webbrowser.open(j.url)

    def _existing_files(self, j: Job) -> list[Path]:
        return [Path(f) for f in j.files if Path(f).exists()]

    def open_files(self):
        for j in self._sel_jobs()[:5]:
            fs = self._existing_files(j)
            if fs:
                os.startfile(fs[0] if len(fs) == 1 or not j.playlist else fs[0].parent)

    def open_folders(self):
        for j in self._sel_jobs()[:5]:
            fs = self._existing_files(j)
            if fs:
                subprocess.Popen(["explorer", "/select,", str(fs[0])])

    def _on_double(self, ev):
        iid = self.tree.identify_row(ev.y)
        if not iid:
            return
        j = self.jobs.get(int(iid))
        if j and j.status == "完成" and self._existing_files(j):
            self.open_files()
        else:
            self.rename_sel()

    def rename_sel(self):
        js = self._sel_jobs()
        if len(js) != 1:
            return
        j = js[0]
        cur = j.display_name()
        if j.status == "完成" and not j.playlist and self._existing_files(j):
            cur = engine.media_stem(self._existing_files(j)[0])
        hint = "清單資料夾名稱" if j.playlist else "檔案名稱（不含副檔名）"
        new = simpledialog.askstring("重新命名", f"新的{hint}：\n（下載前、下載中、下載後都可以改）",
                                     initialvalue=cur, parent=self)
        if new is None or not new.strip() or new.strip() == cur:
            return
        j.custom_name = new.strip()
        if j.status == "完成":
            self._apply_rename(j)
        elif j.status in ACTIVE:
            j.note = "完成後會套用新名稱"
        self._render(j)
        self._save_queue()

    def clear_custom_name(self):
        for j in self._sel_jobs():
            if j.status not in ("完成",) + ACTIVE:
                j.custom_name = ""
                self._render(j)
        self._save_queue()

    def _apply_rename(self, j: Job) -> None:
        files = self._existing_files(j)
        if not files or not j.custom_name:
            return
        new = engine.safe_name(j.custom_name)
        try:
            if j.playlist:
                folder = files[0].parent
                if all(f.parent == folder for f in files) and folder != Path(j.out_dir) and folder.name != new:
                    dst = _unique(folder.with_name(new))
                    folder.rename(dst)
                    j.files = [str(dst / f.name) for f in files]
            else:
                renamed = []   # 影片與同名字幕一起改（保留字幕的語言代碼）
                for f, dst in zip(files, engine.group_targets(files, engine.media_stem(files[0]), new, files[0].parent)):
                    if f != dst:
                        f.rename(dst)
                    renamed.append(str(dst))
                j.files = renamed
            j.name_used = j.custom_name
            j.note = "已重新命名"
            self.log(f"[#{j.id}] 已重新命名為：{new}", "ok")
        except OSError as e:
            j.note = f"改名失敗：{e}"
            self.log(f"[#{j.id}] 改名失敗：{e}", "err")
        self._render(j)
        self._save_queue()

    def _set_pref(self, e: str):
        for j in self._sel_jobs():
            j.engine_pref = e
            self._render(j)
        self._save_queue()

    def _set_quality(self, q: str):
        for j in self._sel_jobs():
            j.quality_pref = q
            self._render(j)
        self._save_queue()

    # ---- 分析（不下載）
    def analyze_sel(self):
        opts = self.collect_settings()
        for j in self._sel_jobs():
            if j.status in ACTIVE:
                continue
            j._prev_status = j.status
            j.cancel = False
            j.status, j.note = "分析中", ""
            self._render(j)
            threading.Thread(target=self._analyze_job, args=(j, opts), daemon=True).start()

    def _analyze_job(self, j: Job, opts):
        data, err, got_lock = None, "", False
        try:
            if j.media or sites.site_of(j.url):
                eng = "direct" if j.media else "site"
                cmd = engine.engine_cmd(eng) + engine.build_args(opts, j.url, j.playlist, eng, media=j.media, analyze=True)
                if eng == "site":
                    got_lock = self._acquire_browser(j)
                j.cur_engine = eng
                p = self._popen(j, cmd, stdin=subprocess.PIPE)
                if p:
                    for raw in p.stdout:
                        line = raw.decode("utf-8", "replace").rstrip()
                        j.log_lines.append(line)
                        if line.startswith("[analysis] "):
                            data = json.loads(line[len("[analysis] "):])
                        elif line.startswith("ERROR"):
                            err = line
                        elif line.startswith("[驗證]"):
                            j.status = "等待驗證"
                            self.ui(self._notify)
                            self._refresh(j)
                    p.wait()
            else:
                exe = core.find_file("yt-dlp.exe")
                cmd = ([str(exe)] if exe else core.self_cmd() + ["--engine", "yt-dlp"]) + [
                    "-J", "--flat-playlist" if j.playlist else "--no-playlist", "--no-warnings", "--encoding", "utf-8", "--", j.url]
                ck = self.s.get("cookies")
                if ck and ck != "不使用":
                    cmd[-2:-2] = ["--cookies-from-browser", ck]
                rc, out = -1, ""
                if p := self._popen(j, cmd, stdin=subprocess.DEVNULL):
                    try:
                        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
                    except subprocess.TimeoutExpired:
                        core.kill_tree(p)
                        p.communicate()
                        raise RuntimeError("分析逾時") from None
                    rc = p.returncode
                start = out.find("{")
                if rc == 0 and start >= 0:
                    info = json.loads(out[start:])
                    fmts = [f for f in info.get("formats") or [] if f.get("vcodec") not in (None, "none")]
                    data = {"title": info.get("title") or "", "duration": info.get("duration"),
                            "heights": sorted({f["height"] for f in fmts if f.get("height")}, reverse=True),
                            "subtitles": {k: len(v) for k, v in (info.get("subtitles") or {}).items()}}
                else:
                    err = next((l for l in out.splitlines() if l.startswith("ERROR")), out.strip()[-200:])
        except Exception as e:  # noqa: BLE001
            err = str(e)
        finally:
            if got_lock:
                self.browser_lock.release()
            j.proc = None
            j.cur_engine = ""
        if data:
            j.analysis = data
            if data.get("title") and not j.title:
                j.title = data["title"]
            hs = data.get("heights") or []
            j.note = f"分析完成：{'最高 ' + str(hs[0]) + 'p' if hs else '畫質未標示'}，字幕 {len(data.get('subtitles') or {})} 種"
        elif j.cancel:
            j.note = "分析已取消"
        else:
            j.note = f"分析失敗：{self._short_err(err) if err else '沒有結果'}"
            j.last_error = err
        j.status = getattr(j, "_prev_status", "等待中")
        self._refresh(j)
        self.ui(self._save_queue)

    def _set_mode(self, v: str):
        for j in self._sel_jobs():
            j.mode_pref = v
            self._render(j)
        self._save_queue()

    def move_sel(self, d: int, to_top: bool = False):
        sel = [int(i) for i in self.tree.selection()]
        if not sel:
            return
        if to_top:
            for jid in reversed([i for i in self.order if i in sel]):
                self.order.remove(jid)
                self.order.insert(0, jid)
        else:
            seq = self.order if d < 0 else list(reversed(self.order))
            for jid in [i for i in seq if i in sel]:
                k = self.order.index(jid)
                n = k + d
                if 0 <= n < len(self.order) and self.order[n] not in sel:
                    self.order[k], self.order[n] = self.order[n], self.order[k]
        self._refilter()
        self._save_queue()

    def download_now(self):
        for j in self._sel_jobs():
            if j.status in ("失敗", "已取消"):
                self._reset(j)
        self.move_sel(0, to_top=True)
        self.start()

    def redownload(self):
        for j in self._sel_jobs():
            if j.status not in ACTIVE:
                self._reset(j)
        self._refilter()
        self.start()

    def stop_sel(self):
        for j in self._sel_jobs():
            if j.status in ACTIVE:
                self._cancel_job(j)

    def show_job_log(self):
        js = self._sel_jobs()
        if not js:
            return
        j = js[0]
        w = tk.Toplevel(self)
        w.title(f"#{j.id} 紀錄 - {j.display_name()[:60]}")
        w.geometry("960x540")
        info = (f"網址：{j.url}\n狀態：{j.status}   引擎：{j.engine}   備註：{j.note}\n"
                f"檔案：{'; '.join(j.files) or '（無）'}")
        ttk.Label(w, text=info, padding=8, justify="left", wraplength=920).pack(fill="x")
        t = ScrolledText(w, font=("Consolas", 9), wrap="none")
        t.pack(fill="both", expand=True)

        def fill():
            t.configure(state="normal")
            t.delete("1.0", "end")
            t.insert("end", "\n".join(j.log_lines) or "（尚無紀錄）")
            t.see("end")
            t.configure(state="disabled")
        fill()
        bf = ttk.Frame(w, padding=6)
        bf.pack(fill="x")
        ttk.Button(bf, text="重新整理", command=fill).pack(side="left")
        ttk.Button(bf, text="複製全部", command=lambda: self._copy("\n".join(j.log_lines))).pack(side="left", padx=6)

    # ---- 佇列存檔
    def _save_queue(self):
        try:
            data = [self.jobs[i].to_dict() for i in self.order if i in self.jobs]
            core.QUEUE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def _restore_queue(self):
        try:
            data = json.loads(core.QUEUE_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            self._update_total()
            return
        for d in data:
            st = d.get("status", "等待中")
            if st not in ("完成", "失敗", "已取消"):
                st = "等待中"
            d["status"] = st
            j = self._add_job(d.pop("url"), d.pop("playlist"), d.pop("kind"), **d)
            if st == "完成":
                j.progress = 100.0
                self._render(j)
            elif st == "等待中" and (j.media or {}).get("cookies_dropped"):
                j.note = "登入資訊不會存檔；若下載失敗請重新嗅探"
                self._render(j)
        if data:
            self._save_queue()   # 舊版佇列檔可能含 Cookie，立即以不含 Cookie 的內容覆蓋
            self.status.set(f"已還原上次的佇列（{len(data)} 項）")
        self._update_total()

    # ============================================================ 下載
    def start(self):
        if self.updating:
            messagebox.showwarning(core.APP_TITLE, "正在更新元件，請稍候再開始下載。")
            return
        opts = self.collect_settings()
        if not opts["out_dir"]:
            messagebox.showerror(core.APP_TITLE, "請選擇儲存資料夾。")
            return
        Path(opts["out_dir"]).mkdir(parents=True, exist_ok=True)
        if not any(j.status == "等待中" for j in self.jobs.values()):
            self.status.set("佇列中沒有等待下載的項目")
            return
        if self.running:
            return
        self.running = True
        self.btn_start.configure(state="disabled")
        threading.Thread(target=self._dispatcher, args=(opts,), daemon=True).start()

    def _dispatcher(self, opts):
        desc = (f"影片 {opts['v_quality']} {opts['v_container']}" if opts["mode"] == "video"
                else f"音訊 {opts['a_format']} {opts['a_quality']}")
        self.log(f"=== 開始下載（{desc}） ===", "info")
        while self.running:
            with self.lock:
                if not self.running:   # 與 stop_all 互斥：停止之後不可再派出新工作
                    break
                waiting = [self.jobs[i] for i in list(self.order) if i in self.jobs and self.jobs[i].status == "等待中"]
                if not waiting and self.active == 0:
                    break
                if waiting and self.active < opts["concurrency"]:
                    j = waiting[0]
                    j.cancel = False   # 先前分析被停止時留下的旗標不可影響這次下載
                    j.status = "準備中"
                    self.active += 1
                    threading.Thread(target=self._run_job, args=(j, opts), daemon=True).start()
                    continue
            time.sleep(0.25)
        self.running = False
        ok = sum(1 for j in self.jobs.values() if j.status == "完成")
        fail = sum(1 for j in self.jobs.values() if j.status == "失敗")
        self.log(f"=== 全部結束：成功 {ok}、失敗 {fail} ===", "ok" if not fail else "err")
        self.ui(self.btn_start.configure, {"state": "normal"})
        msg = f"下載結束：成功 {ok}、失敗 {fail}"
        if fail:
            msg += "（選取失敗的項目可在下方看到原因；也可以右鍵「用嗅探瀏覽器開啟這個網頁」手動挑選影片）"
        self.ui(self.status.set, msg)
        self.ui(self._save_queue)
        self.ui(self._notify)
        if ok and self.s.get("open_when_done"):
            self.ui(self.open_out)

    def _refresh(self, j):
        self.ui(self._render, j)
        self.ui(self._update_total)

    @staticmethod
    def _short_err(err: str) -> str:
        e = RE_ERR_PREFIX.sub("", err).strip()
        if "confirm you" in e and "bot" in e:
            return "YouTube 要求機器人驗證（可在設定中選 Cookies 來源）"
        if "HTTP Error 403" in e:
            return "HTTP 403 被拒"
        if "HTTP Error 429" in e:
            return "HTTP 429 請求過多"
        if "Unsupported URL" in e:
            return "不支援的網址"
        return e[:90]

    def _run_job(self, j: Job, opts):
        try:
            if j.mode_pref:
                opts = dict(opts, mode=j.mode_pref)
            if j.quality_pref:
                opts = dict(opts, v_quality=j.quality_pref)
            if j.media:
                order = ["direct"]
            else:
                order = [j.engine_pref] if j.engine_pref else engine.enabled_engines(opts, j.url)
            j.out_dir = opts["out_dir"]
            failures = []
            if not order:
                failures.append("沒有支援這個網址的已啟用引擎")
            for eng in order:
                cmd = engine.engine_cmd(eng)
                label = engine.ENGINE_LABEL[eng]
                if not cmd:
                    failures.append(f"{label}：未安裝")
                    continue
                got_lock = False
                if eng in BROWSER_ENGINES:
                    got_lock = self.browser_lock.acquire(blocking=False)
                    if not got_lock:
                        j.status, j.engine = "排隊中", label
                        j.note = "等待其他網站解析完成（專用瀏覽器一次一個）"
                        self._refresh(j)
                        got_lock = self._acquire_browser(j)
                    if not got_lock:
                        j.status, j.note = "已取消", ""
                        break
                try:
                    files_out = core.TMP_DIR / f"job{j.id}-{eng}.txt"
                    files_out.unlink(missing_ok=True)
                    j.engine, j.cur_engine, j.last_error, j.cand = label, eng, "", []
                    j.status = "解析中" if eng in BROWSER_ENGINES else "下載中"
                    j.n_items = j.cur_item = 0
                    j.item = ""
                    j.name_used = j.custom_name
                    j.note = "；".join(failures)
                    self._refresh(j)
                    self.log(f"[#{j.id}] 使用 {label}：{j.url}", "info")
                    j.log_lines.append(f"===== {time.strftime('%H:%M:%S')} {label} =====")
                    args = engine.build_args(opts, j.url, j.playlist, eng, name=j.custom_name or None,
                                             files_out=str(files_out), media=j.media)
                    try:
                        rc = self._exec(j, cmd + args, stdin_pipe=eng in BROWSER_ENGINES)
                    except OSError as e:
                        self.log(f"[#{j.id}] ✘ 無法啟動 {label}：{e}", "err")
                        failures.append(f"{label}：無法啟動")
                        continue
                finally:
                    if got_lock:
                        self.browser_lock.release()
                if j.cancel and rc != 0:   # rc == 0：停止前就已經下載完成
                    j.status, j.note = "已取消", ""
                    break
                if rc == 0:
                    j.files = self._collect_files(j, files_out)
                    j.status, j.progress, j.speed, j.eta = "完成", 100.0, "", ""
                    j.note = f"已改用 {label}（{'；'.join(failures)}）" if failures else ""
                    if j.custom_name and j.custom_name != j.name_used:
                        self.ui(self._apply_rename, j)
                    self.log(f"[#{j.id}] ✔ 完成 {j.display_name()}", "ok")
                    break
                why = self._short_err(j.last_error) if j.last_error else f"exit {rc}"
                failures.append(f"{label}：{why}")
                self.log(f"[#{j.id}] ✘ {label} 失敗：{why}" + ("，改用下一個引擎" if eng != order[-1] else ""), "err")
            if j.status not in ("完成", "已取消"):
                j.status = "失敗"
                j.note = "；".join(failures) or "沒有可用的引擎"
        except Exception as e:  # noqa: BLE001
            j.status = "失敗"
            j.note = f"例外：{e}"
            self.log(f"[#{j.id}] 例外：{e}", "err")
        finally:
            j.proc = None
            j.cur_engine = ""
            with self.lock:
                self.active -= 1
            self._refresh(j)

    def _collect_files(self, j: Job, files_out: Path) -> list[str]:
        paths = []
        try:
            paths = [l.strip() for l in files_out.read_text(encoding="utf-8").splitlines() if l.strip()]
        except OSError:
            pass
        files_out.unlink(missing_ok=True)
        if not paths:
            paths = j.cand
        out, seen = [], set()
        for p in paths:
            if p not in seen and Path(p).is_file():
                seen.add(p)
                out.append(p)
        if out and not j.title and not j.playlist and not j.custom_name:
            j.title = engine.media_stem(Path(out[0]))
        return out

    def _exec(self, j: Job, cmd: list[str], stdin_pipe: bool = False) -> int:
        proc = self._popen(j, cmd, stdin=subprocess.PIPE if stdin_pipe else subprocess.DEVNULL)
        if not proc:
            return -1
        last_ui = 0.0
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", errors="replace").rstrip()
            if not line:
                continue
            m = RE_PCT.match(line)
            if m:
                pct = float(m.group(1))
                if j.n_items:
                    j.progress = min(100.0, ((max(j.cur_item, 1) - 1) + pct / 100) / j.n_items * 100)
                else:
                    j.progress = pct
                j.speed = m.group(2) or ""
                j.eta = m.group(3) or ""
                if j.status not in ("下載中",):
                    j.status = "下載中"
                    if j.note.startswith("需要人工驗證"):
                        j.note = ""
                if time.time() - last_ui > 0.3:
                    last_ui = time.time()
                    self._refresh(j)
                continue
            if len(j.log_lines) < 8000:
                j.log_lines.append(line)
            if line.startswith("[驗證]"):
                j.status = "等待驗證"
                j.note = "需要人工驗證：請在跳出的 Edge 視窗完成驗證"
                self.ui(self._notify)
                self.ui(self.status.set, f"#{j.id} 需要人工驗證 — 請在跳出的 Edge 視窗完成，完成後會自動繼續")
            m = RE_ITEM.search(line)
            if m:
                j.cur_item, j.n_items = int(m.group(1)), int(m.group(2))
                j.item = f"{j.cur_item}/{j.n_items}"
            m = RE_DEST.match(line) or RE_ALREADY.match(line)
            if m:
                p = m.group(1)
                j.cand.append(p)
                if not j.playlist and not j.title and not j.custom_name and not re.search(r"\.f\d+\.\w+$", p):
                    j.title = Path(p).stem
            if RE_POST.match(line) and j.status == "下載中":
                j.status = "後製中"
            if line.startswith("ERROR"):
                j.last_error = line[:400]
                self.log(f"[#{j.id}] {line}", "err")
            else:
                self.log(f"[#{j.id}] {line}")
            self._refresh(j)
        return proc.wait()

    def stop_all(self):
        with self.lock:
            self.running = False
        for j in self.jobs.values():
            if j.status in ACTIVE:
                self._cancel_job(j)
        self.status.set("已停止（網站解析的未完成檔案會保留，重新下載時會接續）")
        self.btn_start.configure(state="normal")

    # ============================================================ 元件/更新
    def _startup(self):
        core.seed_tools(self.log)
        self.refresh_versions()
        missing = [k for k, *_ in core.COMPONENTS
                   if k in ("yt-dlp", "ffmpeg", "deno") and self._ver_cache.get(k) is None]
        if missing:
            self.ui(self._ask_install_missing, missing)
            return
        keys = []
        s = self.s
        if s.get("auto_update") and time.time() - s.get("last_auto_update", 0) > 86400:
            keys += ["yt-dlp", "yt-dlp-module"]
        if self._ver_cache.get("webview2") is None:
            keys.append("webview2")   # 缺少內嵌瀏覽器的 Loader → 自動補上
        if keys:
            self.log(f"[自動更新] {', '.join(keys)}", "info")
            self.ui(self.update_components, keys, True)

    def _ask_install_missing(self, missing):
        names = "、".join(n for k, n, *_ in core.COMPONENTS if k in missing)
        if messagebox.askyesno(core.APP_TITLE, f"尚未找到：{names}\n\n要現在自動下載嗎？（需要網路）"):
            self.update_components(None)

    def refresh_versions(self):
        for key, name, vfn, _u, desc in core.COMPONENTS:
            try:
                v = vfn()
            except Exception as e:  # noqa: BLE001
                v = f"錯誤: {e}"
            self._ver_cache[key] = v
            self.ui(self._set_tool, key, v or "未安裝", None)

    def _set_tool(self, key, ver=None, status=None):
        vals = list(self.ttree.item(key, "values"))
        if ver is not None:
            vals[1] = ver
        if status is not None:
            vals[2] = status
        self.ttree.item(key, values=vals)

    def update_components(self, keys, silent=False):
        if self.updating:
            return
        if self.running or any(j.status in ACTIVE for j in self.jobs.values()):
            if not silent:
                messagebox.showwarning(core.APP_TITLE, "下載進行中，請先停止或等待完成再更新（執行中的檔案無法被取代）。")
            return
        self.collect_settings()
        self.updating = True
        self.btn_upd_all.configure(state="disabled")
        threading.Thread(target=self._do_update, args=(keys, silent), daemon=True).start()

    def _do_update(self, keys, silent):
        comps = [c for c in core.COMPONENTS if keys is None or c[0] in keys]
        ok_all = True
        for key, name, vfn, ufn, _d in comps:
            self.ui(self._set_tool, key, None, "更新中…")
            self.log(f"[更新] {name}", "info")

            def prog(p, key=key):
                self.ui(self.upd_pb.configure, {"value": p})

            try:
                v = core.safe_update(key, ufn, vfn, log=self.log, progress=prog,
                                     channel=self.s.get("channel", "stable"))
                self._ver_cache[key] = v
                self.ui(self._set_tool, key, v or "未安裝", "✔ 已是最新")
                self.log(f"[更新] {name} 完成：{v}", "ok")
            except Exception as e:  # noqa: BLE001
                ok_all = False
                self.ui(self._set_tool, key, None, "✘ 失敗")
                self.log(f"[更新] {name} 失敗：{e}", "err")
            self.ui(self.upd_pb.configure, {"value": 0})
        if keys and {"yt-dlp", "yt-dlp-module"} & set(keys):
            self.s["last_auto_update"] = time.time()
            core.save_settings(self.s)
        self.updating = False
        self.ui(self.btn_upd_all.configure, {"state": "normal"})
        self.ui(self.status.set, "元件更新完成" if ok_all else "部分元件更新失敗，詳見紀錄")
        if not silent and not ok_all:
            self.ui(messagebox.showwarning, core.APP_TITLE, "部分元件更新失敗（詳見紀錄）。\n其他引擎/來源仍可使用。")

    # ============================================================ 網頁嗅探
    def open_sniffer(self, url: str | None = None):
        from .sniffer_ui import SnifferWindow
        if self.sniffer_win and self.sniffer_win.winfo_exists():
            self.sniffer_win.deiconify()
            self.sniffer_win.lift()
            if url:
                self.sniffer_win.url.delete(0, "end")
                self.sniffer_win.url.insert(0, url)
                self.sniffer_win.go()
            return
        self.sniffer_win = SnifferWindow(self, url)

    def add_media_jobs(self, medias: list[dict], start: bool = True) -> int:
        from .site_engine import clean_title
        def ident(m):   # 同一個媒體網址在不同頁面可能是不同影片
            return m["url"], m.get("page_url"), m.get("page_title") or m.get("title")
        stale = {ident(j.media): j for j in self.jobs.values() if j.status != "完成" and j.status not in ACTIVE
                 and (j.media or {}).get("cookies_dropped")}
        known = {j.url for j in self.jobs.values() if j.status != "完成" and j not in stale.values()}
        n = 0
        for m in medias:
            if ident(m) in stale:   # 重新開啟程式後失去登入資訊的項目：以這次嗅探的結果補回
                j = stale.pop(ident(m))
                with self.lock:   # 派工執行緒可能剛好把它拿去下載；已開始的就不動
                    if j.status not in ACTIVE:
                        # 這次仍拿不到 Cookie（例如嗅探視窗已關閉）就保留標記，之後還能再補
                        j.media = m if m.get("cookies") else m | {"cookies_dropped": True}
                        self._reset(j)
                        n += 1
                continue
            if m["url"] in known:
                continue
            self._add_job(m["url"], False, "media", title=clean_title(m.get("title") or ""), media=m)
            n += 1
        self._refilter()
        self._save_queue()
        if n:
            self.status.set(f"已從嗅探加入 {n} 個項目")
        if n and start and not self.running:
            self.start()
        return n

    def on_close(self):
        if self.sniffer_win and self.sniffer_win.winfo_exists():
            self.sniffer_win.close()
        if self.running and not messagebox.askyesno(core.APP_TITLE, "還有下載正在進行，確定要結束嗎？\n（未完成的項目下次開啟時會保留在佇列中）"):
            return
        self.stop_all()
        self.s["geometry"] = self.geometry()
        self.collect_settings()
        self._save_queue()
        self.destroy()


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        c = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not c.exists():
            return c
        i += 1


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("UniVDL.App")
    except Exception:  # noqa: BLE001
        pass
    App().mainloop()
