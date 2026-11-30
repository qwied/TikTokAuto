"""Проба публичных прокси-резолверов YouTube С РАННЕРА GitHub.

Запускается workflow probe-proxy.yml (workflow_dispatch). Печатает в лог,
какие сервисы реально отдают видео из датацентрового IP: cobalt-инстансы,
Invidious, Piped. Ничего не коммитит — только лог.
"""
import json
import requests

VID = "https://www.youtube.com/watch?v=XdzvQoaeaZ0"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126 Safari/537.36")
S = requests.Session()
S.headers["User-Agent"] = UA


def test_cobalt(base):
    body = {"url": VID, "videoQuality": "480", "downloadMode": "auto",
            "youtubeVideoCodec": "h264", "filenameStyle": "basic"}
    r = S.post(base, json=body, timeout=30,
               headers={"Accept": "application/json"})
    d = r.json()
    url = d.get("url") or ""
    if not url:
        return "resp=%s" % json.dumps(d, ensure_ascii=False)[:220]
    rr = S.get(url, headers={"Range": "bytes=0-2000000"}, timeout=90)
    return "OK %s bytes=%d" % (d.get("status"), len(rr.content))


def test_invidious(base):
    vid = VID.split("v=")[1]
    d = S.get(base + "/api/v1/videos/" + vid, timeout=25).json()
    title = d.get("title", "")
    fmts = d.get("adaptiveFormats") or d.get("formats") or []
    prox = None
    for f in fmts:
        u = f.get("url", "")
        if not u:
            continue
        if u.startswith("/"):
            u = base + u
        if "local=true" in u or "/latest_version" in u:
            prox = u
            if f.get("qualityLabel") in ("720p", "480p", "360p"):
                break
    if not prox:
        return "no proxied fmt (%d fmts) title=%r" % (len(fmts), title[:40])
    if "local=true" not in prox:
        prox += ("&" if "?" in prox else "?") + "local=true"
    rr = S.get(prox, headers={"Range": "bytes=0-2000000"}, timeout=90)
    return "OK title=%r bytes=%d" % (title[:40], len(rr.content))


def test_piped(base):
    vid = VID.split("v=")[1]
    d = S.get(base + "/streams/" + vid, timeout=25).json()
    title = d.get("title", "")
    streams = (d.get("videoStreams") or []) + (d.get("audioStreams") or [])
    prox = None
    for f in streams:
        u = f.get("url", "")
        if u and ("proxied" in u or "/proxy/" in u):
            prox = u
            if f.get("videoQuality") in ("720p", "480p", "360p"):
                break
    if not prox:
        return "no proxied stream (%d) title=%r err=%s" % (
            len(streams), title[:30], str(d.get("error"))[:40])
    rr = S.get(prox, headers={"Range": "bytes=0-2000000"}, timeout=90)
    return "OK title=%r bytes=%d" % (title[:40], len(rr.content))


COBALT = [
    "https://api.cobalt.best",
    "https://dwnld.nichind.dev",
    "https://cobalt-api.kwiatekmiki.com",
    "https://cobalt-api.ayo.tf",
    "https://api.dl.ixhby.dev",
    "https://capi.3kh0.net",
    "https://cobalt-backend.canine.tools",
    "https://api.c.obl.rip",
    "https://co.eepy.today",
    "https://cobalt.aujau.net",
    "https://cobalt-api.cosmetICA.xyz",
    "https://cobalt.255x.ru",
]
INV = [
    "https://inv.nadeko.net",
    "https://yewtu.be",
    "https://invidious.nerdvpn.de",
    "https://invidious.f5.si",
    "https://invidious.privacyredirect.com",
    "https://iv.melmac.space",
    "https://invidious.dhusch.de",
    "https://invidious.private.coffee",
    "https://invidious.materialio.us",
    "https://iv.duti.dev",
]
PIPED = [
    "https://pipedapi.kavin.rocks",
    "https://api.piped.private.coffee",
    "https://pipedapi.adminforge.de",
    "https://pipedapi.reallyaweso.me",
]

if __name__ == "__main__":
    print("=== PROBE YouTube proxies from runner ===", flush=True)
    for base in COBALT:
        try:
            print("COBALT", base, "->", test_cobalt(base), flush=True)
        except Exception as e:
            print("COBALT", base, "-> FAIL", repr(e)[:150], flush=True)
    for base in INV:
        try:
            print("INV", base, "->", test_invidious(base), flush=True)
        except Exception as e:
            print("INV", base, "-> FAIL", repr(e)[:150], flush=True)
    for base in PIPED:
        try:
            print("PIPED", base, "->", test_piped(base), flush=True)
        except Exception as e:
            print("PIPED", base, "-> FAIL", repr(e)[:150], flush=True)
    print("=== PROBE done ===", flush=True)
