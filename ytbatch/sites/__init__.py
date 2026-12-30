"""以瀏覽器解析播放器的網站與通用嗅探。規則寫在 rules.json（Windows / Android 共用）。"""
import json
from pathlib import Path
from urllib.parse import urlsplit

RULES: dict = json.loads((Path(__file__).with_name("rules.json")).read_text(encoding="utf-8"))
GENERIC = RULES["_generic"]


def _host_map() -> dict:
    m = {}
    for key, r in RULES.items():
        if not key.startswith("_"):
            for h in r.get("hosts", []):
                m[h.lower()] = key
    return m


SITE_HOSTS = _host_map()
SITE_LABEL = {k: r["label"] for k, r in RULES.items() if not k.startswith("_")}


def site_of(url: str) -> str | None:
    """有專屬規則的網站代號；沒有則 None。"""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    if host in SITE_HOSTS:
        return SITE_HOSTS[host]
    for h, key in SITE_HOSTS.items():   # 其他子網域（例如語系子網域）
        if host.endswith("." + h.removeprefix("www.")):
            return key
    return None


def rule_for(url: str | None) -> dict:
    """完整規則：專屬規則覆蓋在通用規則之上。"""
    key = site_of(url) if url else None
    r = dict(GENERIC)
    if key:
        r.update(RULES[key])
    r["key"] = key or "_generic"
    return r
