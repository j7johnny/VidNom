"""嗅探面板：開啟互動式嗅探瀏覽器，即時列出偵測到的媒體，勾選後加入下載佇列。"""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from urllib.parse import urlsplit

from .sites.live import LiveSniffer, MediaItem

UI_FONT = "Microsoft JhengHei UI"


def _dur(s) -> str:
    if not s:
        return ""
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _size(n) -> str:
    if not n:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class SnifferWindow(tk.Toplevel):
    def __init__(self, app, url: str | None = None):
        super().__init__(app)
        self.app = app
        self.title("網頁嗅探 — 萬用影片下載器")
        self.geometry("1080x560")
        self.minsize(760, 380)
        try:
            from . import core
            ico = core.APP_DIR / ("icon.ico" if core.FROZEN else "assets/icon.ico")
            if ico.exists():
                self.iconbitmap(str(ico))
        except tk.TclError:
            pass
        self.q: queue.Queue = queue.Queue()
        self.sniffer: LiveSniffer | None = None
        self.items: dict[int, MediaItem] = {}
        self._build(url)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(150, self._poll)
        self.open_browser(url)

    # ------------------------------------------------------------ 版面
    def _build(self, url):
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.url = ttk.Entry(top, font=(UI_FONT, 11))
        self.url.pack(side="left", fill="x", expand=True)
        if url:
            self.url.insert(0, url)
        self.url.bind("<Return>", lambda e: self.go())
        ttk.Button(top, text="前往", style="Accent.TButton", command=self.go, width=6).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="← 上一頁", command=lambda: self.sniffer and self.sniffer.alive and self.sniffer.back()).pack(side="left", padx=(6, 0))
        ttk.Button(top, text="⟳", width=3, command=lambda: self.sniffer and self.sniffer.alive and self.sniffer.reload()).pack(side="left", padx=(6, 0))
        self.reopen_btn = ttk.Button(top, text="重新開啟瀏覽器", command=lambda: self.open_browser(self._url()))
        self.status = ttk.Label(f, text="正在開啟嗅探瀏覽器…", style="Muted.TLabel", wraplength=1040, justify="left")
        self.status.pack(anchor="w", pady=(6, 6), fill="x")

        opt = ttk.Frame(f)
        opt.pack(fill="x", pady=(0, 6))
        self.hide = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt, text="隱藏疑似廣告、小片段與畫質分支", variable=self.hide, command=self._refill).pack(side="left")
        self.count = ttk.Label(opt, text="", style="Muted.TLabel")
        self.count.pack(side="right")

        tf = ttk.Frame(f)
        tf.pack(fill="both", expand=True)
        cols = ("kind", "q", "dur", "size", "page", "note", "url")
        heads = ("類型", "畫質", "時長", "大小", "來源頁面", "備註", "媒體網址")
        widths = (60, 190, 70, 80, 220, 140, 300)
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=40, anchor="center" if c in ("kind", "dur", "size") else "w",
                             stretch=c in ("page", "url"))
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.tag_configure("dim", foreground="#8a8a8a")
        self.tree.tag_configure("drm", foreground=self.app.colors.get("fail", "#c62828"))
        self.tree.tag_configure("best", foreground=self.app.colors.get("done", "#1f7a1f"))
        self.tree.bind("<Double-1>", lambda e: self.download(start=True))
        self.tree.bind("<Return>", lambda e: self.download(start=True))
        self.empty = ttk.Label(self.tree, text="還沒有偵測到媒體 — 在嗅探瀏覽器中播放影片看看", style="Muted.TLabel")
        self.empty.place(relx=0.5, rely=0.45, anchor="center")

        bf = ttk.Frame(f)
        bf.pack(fill="x", pady=(8, 0))
        ttk.Button(bf, text="⬇ 下載選取", style="Accent.TButton", command=lambda: self.download(start=True)).pack(side="left")
        ttk.Button(bf, text="加入佇列（不立即開始）", command=lambda: self.download(start=False)).pack(side="left", padx=6)
        ttk.Button(bf, text="複製網址", command=self.copy).pack(side="left")
        ttk.Button(bf, text="清空清單", command=self.clear).pack(side="left", padx=6)
        ttk.Label(bf, text="提示：嗅探到的網址常帶有時效，建議偵測到後盡快下載。受 DRM 保護的串流無法下載。",
                  style="Muted.TLabel").pack(side="right")

    def _url(self) -> str:
        u = self.url.get().strip()
        if u and not u.startswith(("http://", "https://")):
            u = "https://" + u
        return u

    # ------------------------------------------------------------ 瀏覽器
    def open_browser(self, url=None):
        if self.sniffer and self.sniffer.alive:
            return
        self.reopen_btn.pack_forget()
        self.status.configure(text="正在開啟嗅探瀏覽器…")
        self.sniffer = LiveSniffer(lambda k, o: self.q.put((k, o)))

        def run():
            try:
                self.sniffer.start(url or None)
            except Exception as e:  # noqa: BLE001
                self.q.put(("status", f"無法開啟嗅探瀏覽器：{e}"))
                self.q.put(("closed", None))
        threading.Thread(target=run, daemon=True).start()

    def go(self):
        u = self._url()
        if not u:
            return
        if self.sniffer and self.sniffer.alive:
            self.sniffer.navigate(u)
            self.status.configure(text=f"已在嗅探瀏覽器開啟：{u}")
        else:
            self.open_browser(u)

    def close(self):
        if self.sniffer and self.sniffer.alive:
            threading.Thread(target=self.sniffer.stop, daemon=True).start()
        self.app.sniffer_win = None
        self.destroy()

    # ------------------------------------------------------------ 清單
    def _poll(self):
        try:
            for _ in range(200):
                kind, obj = self.q.get_nowait()
                if kind in ("media", "update"):
                    self.items[obj.id] = obj
                    self._upsert(obj)
                elif kind == "status":
                    self.status.configure(text=obj)
                elif kind == "closed":
                    self.status.configure(text="嗅探瀏覽器已關閉。清單中的項目仍可下載（網址若已過期需重新嗅探）。")
                    self.reopen_btn.pack(side="left", padx=(6, 0))
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(200, self._poll)

    def _row(self, it: MediaItem):
        note = it.note
        if it.drm:
            note = "受 DRM 保護，無法下載"
        elif it.hidden_reason():
            note = (note + " · " if note else "") + it.hidden_reason()
        page = (self.sniffer.page_title_for(it) if self.sniffer else it.page_title) or urlsplit(it.page_url).hostname or ""
        return (it.kind, it.quality(), _dur(it.duration), _size(it.size), page, note, it.url)

    def _upsert(self, it: MediaItem):
        iid = str(it.id)
        visible = not (self.hide.get() and (it.hidden_reason() or it.drm))
        if not visible:
            if self.tree.exists(iid):
                self.tree.delete(iid)
        else:
            tag = "drm" if it.drm else ("dim" if it.hidden_reason() else ("best" if it.variants or it.kind in ("HLS", "DASH") else ""))
            if self.tree.exists(iid):
                self.tree.item(iid, values=self._row(it), tags=(tag,))
            else:
                self.tree.insert("", 0, iid=iid, values=self._row(it), tags=(tag,))
        shown = len(self.tree.get_children())
        self.count.configure(text=f"偵測到 {len(self.items)} 個媒體，顯示 {shown} 個")
        if shown:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.45, anchor="center")

    def _refill(self):
        self.tree.delete(*self.tree.get_children())
        for it in sorted(self.items.values(), key=lambda x: x.id):
            self._upsert(it)

    def clear(self):
        self.items.clear()
        if self.sniffer:
            self.sniffer.items.clear()
            self.sniffer.by_id.clear()
        self._refill()

    def _selected(self) -> list[MediaItem]:
        return [self.items[int(i)] for i in self.tree.selection() if int(i) in self.items]

    def copy(self):
        its = self._selected()
        if its:
            self.clipboard_clear()
            self.clipboard_append("\n".join(i.url for i in its))
            self.app._clip_last = "\n".join(i.url for i in its)

    def download(self, start=True):
        its = self._selected()
        if not its:
            messagebox.showinfo("網頁嗅探", "請先在清單中選取要下載的媒體。", parent=self)
            return
        drm = [i for i in its if i.drm]
        its = [i for i in its if not i.drm]
        if drm and not its:
            messagebox.showwarning("網頁嗅探", "選取的媒體受 DRM 保護，無法下載。", parent=self)
            return
        medias = []
        for it in its:
            cookies = []
            if self.sniffer and self.sniffer.alive:
                try:
                    cookies = self.sniffer.cookies_for(it.url, it.page_url)
                except Exception:  # noqa: BLE001
                    pass
            title = self.sniffer.page_title_for(it) if self.sniffer else (it.page_title or "video")
            page_title = title   # 未加後綴的原始標題，用來辨識是不是同一部影片
            if len(its) > 1 and sum(1 for o in its if o.page_title == it.page_title) > 1:
                title += f" ({it.quality() or it.kind})"
            medias.append({"url": it.url, "kind": it.kind, "page_url": it.page_url, "title": title,
                           "page_title": page_title,
                           "headers": it.headers, "cookies": cookies, "quality": it.quality(),
                           "duration": it.duration})
        n = self.app.add_media_jobs(medias, start=start)
        self.status.configure(text=f"已加入 {n} 個項目到下載佇列" + (f"（略過 {len(drm)} 個 DRM 項目）" if drm else ""))
