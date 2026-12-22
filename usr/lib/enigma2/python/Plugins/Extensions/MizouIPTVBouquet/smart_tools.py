# -*- coding: utf-8 -*-
"""
Smart Bouquet Engine for Mizou IPTV Bouquet (v2.1.1)
1. Dead Stream Auto-Cleaner (fast sample or full HTTP probe with safety threshold)
2. Unified Smart Fallback Bouquet (Primary -> Backup automatic failover per channel)
3. Smart Favorites / Cross-Server Bouquet (keyword extraction across ALL servers)
4. Persistent channel cache so smart bouquets rebuild instantly without re-downloading.
Python 2/3 standard library only — zero external dependencies.
"""
from __future__ import print_function
import io
import json
import os
import re
import ssl
import time

try:
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
    from urllib.parse import urlparse
except ImportError:
    from urllib2 import Request, urlopen, HTTPError
    from urlparse import urlparse

CACHE_PATH = "/etc/enigma2/mizou_iptv_channels_cache.json"
UA = "VLC/3.0.18 LibVLC/3.0.18"
_QUALITY_RE = re.compile(
    r"\b(4k|uhd|fhd|hd|sd|hevc|h265|h264|raw|50fps|60fps|vip|backup|bkp|hq|lq|multi|sub|ar|fr|en|tr|es|de|it)\b",
    re.I,
)
_PREFIX_RE = re.compile(r"^\s*(?:\[[^\]]+\]|\([^\)]+\)|\|[^\|]+\||[a-z]{2,4}\s*[:\|-])\s*", re.I)


def normalize_channel_key(name):
    s = (name or "").strip()
    if not s:
        return ""
    for _ in range(2):
        s = _PREFIX_RE.sub("", s)
    s = _QUALITY_RE.sub(" ", s)
    s = re.sub(r"[^a-zA-Z0-9\u0600-\u06FF]+", "", s).lower()
    return s


def _clean_label(text):
    return re.sub(r"[\r\n]+", " ", (text or "")).strip()


def _host_of(url):
    try:
        return (urlparse(url).netloc or "").lower()
    except Exception:
        return ""


def _to_utf8(val):
    if isinstance(val, bytes):
        return val
    try:
        return val.encode("utf-8", errors="ignore")
    except Exception:
        return str(val)


def load_channel_cache():
    if not os.path.isfile(CACHE_PATH):
        return {}
    try:
        with io.open(CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_raw_cache(cache):
    parent = os.path.dirname(CACHE_PATH)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    tmp = CACHE_PATH + ".tmp"
    text = json.dumps(cache, ensure_ascii=False)
    with open(tmp, "wb") as f:
        f.write(_to_utf8(text))
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.rename(tmp, CACHE_PATH)


def save_channel_cache(slug, src, channels):
    cache = load_channel_cache()
    compact = []
    for ch in channels[:12000]:
        url = (ch.get("url") or "").strip()
        if not url:
            continue
        compact.append({
            "name": _clean_label(ch.get("name") or "Channel"),
            "group": _clean_label(ch.get("group") or "General"),
            "url": url,
            "tvg_id": (ch.get("tvg_id") or "").strip(),
            "logo": (ch.get("logo") or "").strip(),
            "alive": ch.get("alive"),
        })
    cache[slug] = {
        "name": _clean_label(src.get("name") or slug),
        "role": "backup" if src.get("role") == "backup" else "primary",
        "updated": time.strftime("%Y-%m-%d %H:%M"),
        "channels": compact,
    }
    _save_raw_cache(cache)


def remove_channel_cache(slug):
    cache = load_channel_cache()
    if slug in cache:
        del cache[slug]
        _save_raw_cache(cache)


def probe_stream_url(url, timeout=3):
    """Fast reachability check. Returns True if alive, False if definitively dead."""
    u = (url or "").strip()
    if not u.lower().startswith(("http://", "https://")):
        return False
    # Method 1: lightweight HEAD request
    for method, headers in (
        ("HEAD", {"User-Agent": UA}),
        ("GET", {"User-Agent": UA, "Range": "bytes=0-255"}),
    ):
        try:
            req = Request(u, headers=headers)
            if method == "HEAD":
                req.get_method = lambda: "HEAD"
            try:
                resp = urlopen(req, timeout=timeout)
            except HTTPError as he:
                # 401/403/405/406/416 mean server responded (stream auth or HEAD disabled)
                if he.code in (401, 403, 405, 406, 416):
                    if method == "HEAD" and he.code == 405:
                        continue
                    return True
                if he.code in (404, 410, 451, 502, 503, 504):
                    return False
                return True
            except Exception as exc:
                msg = str(exc).lower()
                if "ssl" in msg or "certificate" in msg or "verify" in msg:
                    ctx = ssl._create_unverified_context()
                    resp = urlopen(req, timeout=timeout, context=ctx)
                else:
                    raise
            code = getattr(resp, "status", None) or getattr(resp, "code", 200)
            try:
                resp.close()
            except Exception:
                pass
            return int(code) < 400 or int(code) in (401, 403, 405, 406, 416)
        except HTTPError as he:
            if he.code in (404, 410, 502, 503, 504):
                return False
            return True
        except Exception:
            if method == "HEAD":
                continue
            return False
    return False


def clean_dead_streams(channels, cleaner_cfg, log_fn=None):
    """Probes sample or full channel list and drops confirmed dead streams safely."""
    if not channels or not cleaner_cfg.get("enabled", True):
        return channels, 0
    mode = str(cleaner_cfg.get("probe_mode") or "sample").lower()
    if mode == "off":
        return channels, 0
    timeout = max(1, min(10, int(cleaner_cfg.get("timeout_sec") or 3)))
    sample_size = max(5, min(200, int(cleaner_cfg.get("sample_size") or 25)))

    total = len(channels)
    if mode == "full":
        indices = list(range(total))
        max_budget = 60.0
    else:
        if total <= sample_size:
            indices = list(range(total))
        else:
            step = float(total - 1) / float(sample_size - 1)
            indices = sorted(set(int(round(i * step)) for i in range(sample_size)))
        max_budget = 25.0

    started = time.time()
    checked = 0
    alive_cnt = 0
    dead_indices = set()
    dead_hosts = {}
    alive_hosts = set()

    for idx in indices:
        if (time.time() - started) > max_budget:
            break
        ch = channels[idx]
        url = ch.get("url") or ""
        host = _host_of(url)
        ok = probe_stream_url(url, timeout=timeout)
        checked += 1
        ch["alive"] = bool(ok)
        if ok:
            alive_cnt += 1
            if host:
                alive_hosts.add(host)
        else:
            dead_indices.add(idx)
            if host:
                dead_hosts[host] = dead_hosts.get(host, 0) + 1

    # Safety rail: if 0 alive out of >=4 checks, receiver may have transient DNS/network hiccup
    if checked >= 4 and alive_cnt == 0:
        if log_fn:
            log_fn("dead cleaner safety rail: 0/%d alive (possible local network issue); keeping all %d channels marked dead=False/None." % (checked, total))
        return channels, 0

    kept = []
    removed = 0
    for idx, ch in enumerate(channels):
        if idx in dead_indices:
            removed += 1
            continue
        kept.append(ch)

    if log_fn:
        log_fn("dead cleaner (%s): checked=%d alive=%d removed=%d kept=%d" % (mode, checked, alive_cnt, removed, len(kept)))
    return kept, removed


def _ordered_servers(sources, cache):
    role_map = {}
    order_map = {}
    for idx, s in enumerate(sources or []):
        sid = s.get("id")
        if sid:
            role_map[sid] = "backup" if s.get("role") == "backup" else "primary"
            order_map[sid] = idx
    items = []
    for sid, entry in cache.items():
        if not isinstance(entry, dict) or not entry.get("channels"):
            continue
        role = role_map.get(sid, entry.get("role") or "primary")
        pri = 0 if role == "primary" else 1
        items.append((pri, order_map.get(sid, 999), sid, role, entry))
    items.sort(key=lambda x: (x[0], x[1], x[2]))
    return items


def build_unified_fallback_bouquet(sources, cache, cfg, ref_builder, epg_ref_builder, write_fn, log_fn=None):
    """Creates ONE unified bouquet across all servers preferring primary & live backup fallback."""
    ordered = _ordered_servers(sources, cache)
    if not ordered:
        return None, 0, 0, []

    cleaner_cfg = cfg.get("stream_cleaner", {})
    bname = _clean_label(cleaner_cfg.get("unified_bouquet_name") or "Mizou Unified Smart")
    chosen = {}
    order_keys = []
    fallbacks_used = 0

    for _pri, _ord, sid, role, entry in ordered:
        for ch in entry.get("channels") or []:
            key = normalize_channel_key(ch.get("name")) or _clean_label(ch.get("name")).lower()
            if not key:
                continue
            cand = {
                "name": _clean_label(ch.get("name") or "Channel"),
                "group": _clean_label(ch.get("group") or "General"),
                "url": (ch.get("url") or "").strip(),
                "tvg_id": (ch.get("tvg_id") or "").strip(),
                "logo": (ch.get("logo") or "").strip(),
                "alive": ch.get("alive"),
                "server_id": sid,
                "server_role": role,
            }
            if key not in chosen:
                chosen[key] = cand
                order_keys.append(key)
            else:
                cur = chosen[key]
                # Replace dead primary/backup with a verified live or unchecked backup
                if cur.get("alive") is False and cand.get("alive") is not False:
                    chosen[key] = cand
                    fallbacks_used += 1
                elif not cur.get("tvg_id") and cand.get("tvg_id"):
                    cur["tvg_id"] = cand["tvg_id"]
                elif not cur.get("logo") and cand.get("logo"):
                    cur["logo"] = cand["logo"]

    grouped = {}
    out_channels = []
    idx = 1
    for key in order_keys:
        ch = chosen[key]
        ch["order"] = idx
        ref_key = "uni|%s|%d" % (ch.get("tvg_id") or ch["name"], idx)
        ch["stream_ref"] = ref_builder(ref_key, idx)
        ch["epg_ref"] = epg_ref_builder(ref_key, idx)
        grouped.setdefault(ch["group"] or "General", []).append(ch)
        out_channels.append(ch)
        idx += 1

    lines = ["#NAME %s" % bname]
    add_markers = cfg.get("bouquet", {}).get("add_group_markers", True)
    for gname, items in grouped.items():
        if add_markers:
            lines.append("#SERVICE 1:64:0:0:0:0:0:0:0:0::-- %s --" % gname)
            lines.append("#DESCRIPTION -- %s --" % gname)
        for ch in items:
            enc_url = ch["url"].replace(":", "%3a").replace(" ", "%20")
            lines.append("#SERVICE %s%s:%s" % (ch["stream_ref"], enc_url, ch["name"]))
            lines.append("#DESCRIPTION %s" % ch["name"])

    fn = "userbouquet.mizou_unified_smart.tv"
    write_fn(fn, "\n".join(lines) + "\n")
    if log_fn:
        log_fn("unified fallback bouquet: %d channels across %d servers (fallbacks=%d)" % (len(out_channels), len(ordered), fallbacks_used))
    return fn, len(out_channels), fallbacks_used, out_channels


def parse_keywords(raw_keywords):
    if isinstance(raw_keywords, list):
        items = raw_keywords
    else:
        items = re.split(r"[,;\n]+", str(raw_keywords or ""))
    out = []
    seen = set()
    for it in items:
        kw = _clean_label(it)
        if kw and kw.lower() not in seen:
            seen.add(kw.lower())
            out.append(kw)
    return out


def build_smart_favorites_bouquet(sources, cache, cfg, ref_builder, epg_ref_builder, write_fn, log_fn=None):
    """Collects keyword-matching channels across ALL servers into ONE ordered favorite bouquet."""
    fav_cfg = cfg.get("smart_favorites", {})
    if not fav_cfg.get("enabled", True):
        return None, 0, []
    keywords = parse_keywords(fav_cfg.get("keywords") or "beIN, MBC, SSC, Canal+")
    if not keywords:
        return None, 0, []
    ordered = _ordered_servers(sources, cache)
    if not ordered:
        return None, 0, []

    bname = _clean_label(fav_cfg.get("bouquet_name") or "Mizou Smart Favorites")
    grouped = {}
    used_keys = set()
    out_channels = []
    idx = 1

    # Build best candidate per normalized name first (primary live > backup live > unchecked)
    best_by_key = {}
    for _pri, _ord, sid, role, entry in ordered:
        for ch in entry.get("channels") or []:
            nm = _clean_label(ch.get("name") or "")
            if not nm:
                continue
            key = normalize_channel_key(nm) or nm.lower()
            cand = {
                "name": nm,
                "group": _clean_label(ch.get("group") or "Favorites"),
                "url": (ch.get("url") or "").strip(),
                "tvg_id": (ch.get("tvg_id") or "").strip(),
                "logo": (ch.get("logo") or "").strip(),
                "alive": ch.get("alive"),
                "server_name": entry.get("name") or sid,
            }
            if key not in best_by_key:
                best_by_key[key] = cand
            elif best_by_key[key].get("alive") is False and cand.get("alive") is not False:
                best_by_key[key] = cand

    for kw in keywords:
        kw_low = kw.lower()
        kw_norm = re.sub(r"[^a-zA-Z0-9\u0600-\u06FF]+", "", kw_low)
        hits = []
        for key, cand in best_by_key.items():
            if key in used_keys:
                continue
            nm_low = cand["name"].lower()
            grp_low = cand["group"].lower()
            if kw_low in nm_low or kw_low in grp_low or (kw_norm and kw_norm in key):
                used_keys.add(key)
                hits.append(cand)
        hits.sort(key=lambda c: c["name"].lower())
        if hits:
            grouped[kw] = hits

    lines = ["#NAME %s" % bname]
    for kw in keywords:
        items = grouped.get(kw) or []
        if not items:
            continue
        lines.append("#SERVICE 1:64:0:0:0:0:0:0:0:0::-- %s --" % kw)
        lines.append("#DESCRIPTION -- %s --" % kw)
        for ch in items:
            ch_copy = dict(ch)
            ch_copy["order"] = idx
            ref_key = "fav|%s|%d" % (ch_copy.get("tvg_id") or ch_copy["name"], idx)
            ch_copy["stream_ref"] = ref_builder(ref_key, idx)
            ch_copy["epg_ref"] = epg_ref_builder(ref_key, idx)
            enc_url = ch_copy["url"].replace(":", "%3a").replace(" ", "%20")
            lines.append("#SERVICE %s%s:%s" % (ch_copy["stream_ref"], enc_url, ch_copy["name"]))
            lines.append("#DESCRIPTION %s" % ch_copy["name"])
            out_channels.append(ch_copy)
            idx += 1

    if not out_channels:
        return None, 0, []

    fn = "userbouquet.mizou_smart_favorites.tv"
    write_fn(fn, "\n".join(lines) + "\n")
    if log_fn:
        log_fn("smart favorites bouquet: %d channels matched keywords=%s" % (len(out_channels), ", ".join(keywords)))
    return fn, len(out_channels), out_channels
