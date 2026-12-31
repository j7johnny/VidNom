"""由 yt-dlp 各網站模組的測試網址產生「認得的網站」清單（網域 → 顯示名稱）。
用法：python known_sites.py <輸出檔>。需要 yt-dlp。"""
import json, sys
from urllib.parse import urlsplit
from yt_dlp.extractor import gen_extractor_classes

NAMES = {"youtube.com": "YouTube", "youtu.be": "YouTube", "bilibili.com": "Bilibili", "b23.tv": "Bilibili", "vimeo.com": "Vimeo", "facebook.com": "Facebook",
         "fb.watch": "Facebook", "instagram.com": "Instagram", "tiktok.com": "TikTok", "x.com": "X", "twitter.com": "X", "twitch.tv": "Twitch",
         "soundcloud.com": "SoundCloud", "dailymotion.com": "Dailymotion", "dai.ly": "Dailymotion", "reddit.com": "Reddit", "ted.com": "TED",
         "threads.net": "Threads", "nicovideo.jp": "niconico", "weibo.com": "微博", "douyin.com": "抖音", "bandcamp.com": "Bandcamp"}
SKIP = {"google.com", "example.com", "github.com", "github.io", "wikipedia.org", "amazonaws.com", "cloudfront.net", "archive.ph"}
TWO = {"co", "com", "net", "org", "gov", "edu", "ac", "or", "ne", "go"}

def base(h):
    p = h.split(".")
    return ".".join(p[-3:] if len(p) > 2 and len(p[-1]) == 2 and p[-2] in TWO else p[-2:])

hosts = {}
for ie in gen_extractor_classes():
    if ie.IE_NAME == "generic" or not ie.working() or getattr(ie, "_VALID_URL", None) in (None, False):
        continue
    for t in ie.get_testcases(include_onlymatching=True):
        u = t.get("url", "")
        if not u.startswith("http") or not ie.suitable(u):
            continue
        h = (urlsplit(u).hostname or "").lower().removeprefix("www.")
        b = base(h)
        if not h or h.replace(".", "").isdigit() or h in SKIP:
            continue
        key = h if b in SKIP else b
        hosts.setdefault(key, NAMES.get(key, key))
for k, v in NAMES.items():
    hosts[k] = v
json.dump(dict(sorted(hosts.items())), open(sys.argv[1], "w", encoding="utf-8", newline="\n"), ensure_ascii=False, indent=0)
print(len(hosts))
