"""以瀏覽器解析播放器的網站與通用嗅探。規則寫在 rules.json（Windows / Android 共用）。"""
import json
import re
from pathlib import Path
from urllib.parse import quote, unquote_plus, urlsplit

RULES: dict = json.loads((Path(__file__).with_name("rules.json")).read_text(encoding="utf-8"))
GENERIC = RULES["_generic"]


# 只影響授權時效或讀取範圍、不影響「是哪一部影片」的查詢參數。
# 寧可少列：漏列只會讓同一部影片重複出現，多列則會把不同影片當成同一部。
VOLATILE_PARAM = re.compile(r"(?:(?:(?:access|auth)[-_]?)?token|expires?|exp|sig|signature|hmac|policy|key-pair-id|hdn(?:ts|ea|tl)|x-(?:amz|goog)-.+"
                            r"|range|bytestart|byteend|rn|rbuf|_hls_(?:msn|part|skip)|_)", re.I)


# Azure 儲存體的簽章網址（SAS）：名稱太短，只有同時帶 sig 與 sv 時才視為授權參數
AZURE_SAS = frozenset("sv ss srt st se sr sp sip spr si sig skoid sktid skt ske sks skv".split())


def query_params(url: str) -> list[tuple[str, str]]:
    """查詢參數（去掉短效授權與範圍參數）：名稱已解碼，值保留原始編碼與順序。"""
    pairs = [(unquote_plus(k), v) for k, _, v in (seg.partition("=") for seg in urlsplit(url).query.split("&"))]
    names = {k for k, _ in pairs}
    signed = AZURE_SAS if {"sig", "sv"} <= names else ()
    return [(k, v) for k, v in pairs if k and k not in signed and not VOLATILE_PARAM.fullmatch(k)]


def media_key(url: str) -> str:
    """辨識同一個媒體檔用的鍵：忽略短效參數，但保留 ?id=… 這類決定內容的參數。"""
    sp = urlsplit(url)
    q = "&".join(f"{quote(k, safe='')}={v}" for k, v in sorted(query_params(url), key=lambda kv: kv[0]))   # 同名參數的先後有意義
    return f"{sp.netloc}{sp.path}" + (f"?{q}" if q else "")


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
