"""手機端測試用的本機網站：模擬各種影片來源。用法：python test_server.py <ffmpeg> <工作資料夾> [埠]
模擬器以 http://10.0.2.2:<埠>/ 連入。"""
import http.server, json, os, re, struct, subprocess, sys, time, zlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FF, ROOT, PORT = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 8099
SEC = 40
def ff(*a): subprocess.run([FF, "-v", "error", "-y", *map(str, a)], check=True, cwd=ROOT)
def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
PNG = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")) + chunk(b"IEND", b"")

def build():
    if (ROOT / "done").exists(): return
    ROOT.mkdir(parents=True, exist_ok=True)
    for h, w, br in ((720, 1280, "1500k"), (360, 640, "400k")):
        ff("-f", "lavfi", "-i", f"testsrc2=s={w}x{h}:r=25:d={SEC}", "-f", "lavfi", "-i", f"sine=440:d={SEC}", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", br, "-g", 50, "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", f"{h}.mp4")
    (ROOT / "key.bin").write_bytes(bytes(range(16))); (ROOT / "key.info").write_text("key.bin\nkey.bin\n")
    for h in (720, 360):
        for d in ("aes", "png", "fmp4"): (ROOT / d / str(h)).mkdir(parents=True, exist_ok=True)
        ff("-i", f"{h}.mp4", "-c", "copy", "-hls_time", 2, "-hls_list_size", 0, "-hls_key_info_file", "key.info", "-hls_segment_filename", f"aes/{h}/%03d.ts", f"aes/{h}/i.m3u8")
        ff("-i", f"{h}.mp4", "-c", "copy", "-hls_time", 2, "-hls_list_size", 0, "-hls_segment_filename", f"png/{h}/%03d.ts", f"png/{h}/i.m3u8")
        for f in (ROOT / "png" / str(h)).glob("*.ts"): f.write_bytes(PNG + f.read_bytes())
        ff("-i", f"{h}.mp4", "-an", "-c", "copy", "-hls_time", 2, "-hls_list_size", 0, "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", f"fmp4/{h}/%03d.m4s", f"fmp4/{h}/i.m3u8")
        p = ROOT / "aes" / str(h) / "i.m3u8"; p.write_text(p.read_text().replace('URI="key.bin"', 'URI="/key.bin"'))
    (ROOT / "fmp4/a").mkdir(exist_ok=True)
    ff("-i", "720.mp4", "-vn", "-c", "copy", "-hls_time", 2, "-hls_list_size", 0, "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", "fmp4/a/%03d.m4s", "fmp4/a/i.m3u8")
    inf = lambda x="": "#EXTM3U\n" + x + "".join(f"#EXT-X-STREAM-INF:BANDWIDTH={b},RESOLUTION={w}x{h}{',AUDIO=\"a\",SUBTITLES=\"s\"' if x else ''}\n{h}/i.m3u8\n" for h, w, b in ((360, 640, 500000), (720, 1280, 1700000)))
    (ROOT / "aes/master.m3u8").write_text(inf()); (ROOT / "png/master.m3u8").write_text(inf())
    (ROOT / "fmp4/master.m3u8").write_text(inf('#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="zh",DEFAULT=YES,URI="a/i.m3u8"\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="中文",LANGUAGE="zh-TW",URI="s.m3u8"\n'), encoding="utf-8")
    (ROOT / "fmp4/s.m3u8").write_text("#EXTM3U\n#EXTINF:20,\n/s1.vtt\n#EXTINF:20,\n/s2.vtt\n#EXT-X-ENDLIST\n")
    (ROOT / "s1.vtt").write_text("WEBVTT\n\n00:01.000 --> 00:05.000\n你好，片片獸\n", encoding="utf-8"); (ROOT / "s2.vtt").write_text("WEBVTT\n\n00:21.000 --> 00:25.000\n第二段字幕\n", encoding="utf-8")
    (ROOT / "drm.m3u8").write_text('#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"\n#EXTINF:30,\na.ts\n#EXT-X-ENDLIST\n')
    (ROOT / "done").touch()

STATE = {"verified": False, "slow": 0.0, "renew": 0, "hits": 0}
def page(title, body): return f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><title>{title}</title><body style='font-family:sans-serif'><h1>{title}</h1>{body}".encode()

class H(http.server.SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def __init__(self, *a): super().__init__(*a, directory=str(ROOT))
    def log_message(self, f, *a): sys.stderr.write("%s %s\n" % (self.headers.get("Range", "") if hasattr(self, "headers") and self.headers else "", f % a))
    def send(self, d, t="text/html; charset=utf-8", code=200):
        self.send_response(code); self.send_header("Content-Type", t); self.send_header("Content-Length", str(len(d))); self.end_headers(); self.wfile.write(d)
    def do_GET(self):
        u = urlsplit(self.path); q = parse_qs(u.query); p = u.path
        if p == "/set": STATE.update({k: type(STATE[k])(float(v[0])) for k, v in q.items()}); return self.send(json.dumps(STATE).encode(), "application/json")
        if p in ("/watch", "/token-page"): STATE["hits"] += 1
        if p == "/watch":   # 一般影片頁：兩個來源（串流清單沒有副檔名）、一個廣告、一個 DRM；影片要按播放才載入
            return self.send(page("夜市小吃紀錄片 第 3 集", """<video id=v controls playsinline style='width:100%;background:#123' ></video><button class=play-button style='width:200px;height:60px' onclick="go()">播放</button>
<script>function go(){fetch('/api/list?id=1').then(r=>r.text());fetch('/drm.m3u8');v.src='/360.mp4';v.play()}</script>"""))
        if p == "/dead.m3u8": return self.send(re.sub(rb"\d+\.ts", b"/stub.webp", (ROOT / "png/720/i.m3u8").read_bytes()), "application/x-mpegurl")
        if p == "/stub.webp": return self.send(b"RIFF@\0\0\0WEBPVP8X" + bytes(56), "image/webp")
        if p == "/half.m3u8": return self.send(b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=1280x720\n/dead.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=640x360\n/png/360/i.m3u8\n", "application/x-mpegurl")
        if p in ("/patch.m3u8", "/hole.m3u8", "/flaky.m3u8"):   # 只壞幾段：可以用 360p 補、兩種都沒有、過一會自己恢復
            return self.send(b"".join([b"#EXTM3U\n"] + [b"#EXT-X-STREAM-INF:BANDWIDTH=%d,RESOLUTION=%dx%d\n/part/%s/%d.m3u8\n" % (h, h * 16 // 9, h, p[1:-5].encode(), h) for h in (720, 360)]), "application/x-mpegurl")
        if p.startswith("/part/"):
            _, _, kind, h = p[:-5].split("/"); bad = {"patch": (7, 12), "hole": (7,), "flaky": ()}[kind] if h == "720" or kind != "patch" else ()
            return self.send(re.sub(r"(\d+)\.ts", lambda m: "/stub.webp" if int(m[1]) in bad else f"/png/{h}/{m[0]}" if kind != "flaky" or int(m[1]) not in (3, 5, 7, 12) else f"/flaky/{h}/{m[0]}", (ROOT / f"png/{h}/i.m3u8").read_text()).encode(), "application/x-mpegurl")
        if p.startswith("/flaky/"):   # 圖床暫時轉檔成小圖：前兩次拿到圖片，之後恢復
            STATE[p] = STATE.get(p, 0) + 1
            return self.send(b"RIFF@\0\0\0WEBPVP8X" + bytes(56), "image/webp") if STATE[p] % 3 else self.send((ROOT / ("png/" + p[7:])).read_bytes(), "image/bmp")
        if p == "/gone.m3u8": return self.send(b"no", code=403)
        if p == "/refused": return self.send(page("被拒絕的影片", "<video></video><script>fetch('/gone.m3u8')</script>"))
        if p == "/uploading": return self.send(page("還沒上傳的影片", "<iframe src='/note' style='width:300px;height:200px'></iframe>"))
        if p == "/note": return self.send("<body>Video uploading. Please wait.</body>".encode())
        if p == "/stuck":   # 第一次開啟時播放鍵沒有反應
            STATE["hits"] += 1
            return self.send(page("要重新載入的影片", "<button class=play-button style='width:200px;height:60px' onclick=\"%s\">播放</button>" % ("" if STATE["hits"] % 2 else "fetch('/aes/master.m3u8')")))
        if p == "/api/list": return self.send((ROOT / "aes/master.m3u8").read_bytes().replace(b"\n360/", b"\n/aes/360/").replace(b"\n720/", b"\n/aes/720/"), "text/plain")
        if p in ("/token-page", "/check-page"):
            if p == "/check-page" and not STATE["verified"]:
                return self.send(page("Just a moment...", "<button style='width:220px;height:80px' onclick=\"fetch('/set?verified=1').then(()=>location.reload())\">我是真人</button>"))
            return self.send(page("短效授權影片 | Demo", """<video id=v playsinline style='width:100%;height:300px'></video><track><script>
let k; const renew=()=>fetch('/api/token/generate').then(r=>r.json()).then(j=>{k=j.data;return k});
renew().then(k=>{const u=s=>'/cdn/2026/secretvideo/'+s+'?token='+k.token+'&expires='+k.expires+'&token_path='+encodeURIComponent('/secretvideo/');
fetch(u('master.m3u8')).then(r=>r.text()); v.src='/360.mp4'; v.muted=true; v.play(); setInterval(renew,3000)})</script>"""))
        if p == "/api/token/generate":
            STATE["renew"] += 1; exp = int(time.time()) + 8
            return self.send(json.dumps({"success": True, "data": {"token": f"t{exp}", "expires": exp, "tokenPath": "/secretvideo/"}}).encode(), "application/json")
        if p.startswith("/cdn/2026/secretvideo/"):   # 每個請求都要帶還沒過期的授權
            e = float(q.get("expires", ["0"])[0])
            if q.get("token", [""])[0] != f"t{int(e)}" or e < time.time(): return self.send(b"expired", code=403)
            time.sleep(0.8 + STATE["slow"]); self.path = "/png/" + p.split("/secretvideo/")[1]; return super().do_GET()
        if p.endswith((".ts", ".m4s")): time.sleep(STATE["slow"])
        f = ROOT / p.lstrip("/"); m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if m and f.is_file():
            n = f.stat().st_size; a = int(m[1]); b = min(int(m[2] or n - 1), n - 1)
            if a >= n: return self.send(b"", code=416)
            self.send_response(206); self.send_header("Content-Type", self.guess_type(str(f))); self.send_header("Content-Range", f"bytes {a}-{b}/{n}"); self.send_header("Content-Length", str(b - a + 1)); self.end_headers()
            with f.open("rb") as r:
                r.seek(a); left = b - a + 1
                while left > 0:
                    d = r.read(min(65536, left)); left -= len(d); self.wfile.write(d); time.sleep(STATE["slow"] / 10)
            return
        super().do_GET()
H.extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".m3u8": "application/vnd.apple.mpegurl", ".ts": "image/png", ".m4s": "video/iso.segment", ".vtt": "text/vtt"}
build(); print("ready", flush=True)
http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
