# -*- coding: utf-8 -*-
"""
Mizou IPTV Bouquet Converter & Multi-Bouquet Updater Engine
Python 2/3 compatible for OpenATV, OpenPLi, Pure2, OpenViX, BlackHole.
"""
from __future__ import print_function
import gzip
import io
import json
import os
import re
import ssl
import subprocess
import threading
import time

try:
    from urllib.request import Request, urlopen
    from urllib.parse import quote, urlparse
except ImportError:
    from urllib2 import Request, urlopen
    from urllib import quote
    from urlparse import urlparse

from .epg_bridge import (
    write_epg_mappings,
    trigger_epg_pro_refresh,
    sync_xmltv_to_epgcache,
    get_last_epg_status,
)
from .picon_downloader import download_picons, download_picons_async
from .smart_tools import (
    clean_dead_streams,
    save_channel_cache,
    load_channel_cache,
    remove_channel_cache,
    build_unified_fallback_bouquet,
    build_smart_favorites_bouquet,
)

CONFIG_PATH = "/etc/enigma2/mizou_iptv_config.json"
BOUQUETS_TV = "/etc/enigma2/bouquets.tv"
ENIGMA2_DIR = "/etc/enigma2"
CRON_FILE = "/etc/cron/crontabs/root"
LOG_FILE = "/tmp/mizou_iptv.log"
UA_LIST = [
    "VLC/3.0.18 LibVLC/3.0.18",
    "IPTVSmartersPro",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
]


def default_config():
    return {
        "plugin": "MizouIPTVBouquet",
        "version": "2.1.2",
        "epg_bridge": "EPG Pro Mizou1984",
        "sources": [],
        "bouquet": {
            "stream_type": "4097",
            "layout": "single_marked",
            "namespace_hex": "EEEE0000",
            "onid_hex": "1",
            "add_group_markers": True,
            "strip_quality_tags": False,
        },
        "epg_pro_mizou1984": {
            "enabled": True,
            "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/EPGProMizou1984",
            "data_dir": "/etc/enigma2/epgpro",
            "source_name": "Mizou IPTV (EPG Pro Mizou1984)",
            "xmltv_url": "",
            "auto_build_xtream_xmltv": True,
            "ref_mode": "1_0_1",
            "auto_trigger_after_update": True,
            "fallback_to_normalized_name": True,
            "shared_sqlite_enabled": True,
            "shared_sqlite_path": "/etc/enigma2/epgpro/mizou_epg_bridge.db",
            "pull_posters": True,
        },
        "epg_translator_ai": {
            "enabled": True,
            "plugin_path": "/usr/lib/enigma2/python/Plugins/Extensions/EPGTranslatorAIMizou1984",
            "auto_trigger_after_update": True,
            "target_lang": "ar",
        },
        "stream_cleaner": {
            "enabled": True,
            "probe_mode": "sample",
            "sample_size": 25,
            "timeout_sec": 3,
            "unified_fallback_enabled": True,
            "unified_bouquet_name": "Mizou Unified Smart",
        },
        "smart_favorites": {
            "enabled": True,
            "bouquet_name": "Mizou Smart Favorites",
            "keywords": "beIN, MBC, SSC, Canal+",
        },
        "picons": {
            "enabled": True,
            "target_path": "/usr/share/enigma2/picon",
            "naming": "service_ref",
            "size": "220x132",
            "fallback_repo_url": "",
            "overwrite_existing": False,
            "timeout_seconds": 8,
            "auto_download_on_update": True,
        },
        "schedule": {
            "enabled": True,
            "interval": "24h",
            "cron": "30 4 * * *",
            "update_on_boot": False,
            "reload_bouquets": True,
            "show_screen_notification": True,
        },
        "web_server": {
            "enabled": True,
            "port": 8099,
        },
        "auto_update": {
            "owner": "mizouh1984",
            "repo": "Mizou-IPTV-Bouquet",
            "branch": "main",
            "auto_check_on_start": True,
        },
    }


def _slugify(text, default="mizou_iptv"):
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:32]
    return s or default


def normalize_config(cfg):
    base = default_config()
    if not isinstance(cfg, dict):
        return base
    for key in (
        "bouquet",
        "epg_pro_mizou1984",
        "epg_translator_ai",
        "stream_cleaner",
        "smart_favorites",
        "picons",
        "schedule",
        "web_server",
        "auto_update",
    ):
        if isinstance(cfg.get(key), dict):
            base[key].update(cfg[key])

    # Auto-migrate legacy GitHub owner/repo values so old configs never hit 404
    upd = base.get("auto_update", {})
    if str(upd.get("owner") or "").strip().lower() == "mizou1984":
        upd["owner"] = "mizouh1984"
    if str(upd.get("repo") or "").strip().lower() in ("mizou-iptv-bouquet", "mizouiptvbouquet"):
        upd["repo"] = "Mizou-IPTV-Bouquet"
    if not str(upd.get("branch") or "").strip():
        upd["branch"] = "main"

    sources = cfg.get("sources")
    if isinstance(sources, list):
        base["sources"] = sources
    elif isinstance(cfg.get("source"), dict):
        # Seamless migration from v1 single-source config
        legacy = cfg["source"]
        bq = cfg.get("bouquet", {})
        xt = legacy.get("xtream", {}) if isinstance(legacy.get("xtream"), dict) else {}
        if legacy.get("m3u_url") or xt.get("server"):
            base["sources"] = [{
                "id": bq.get("slug") or "mizou_iptv",
                "name": bq.get("name") or "Mizou IPTV",
                "mode": legacy.get("mode") or "xtream",
                "m3u_url": legacy.get("m3u_url") or "",
                "server": xt.get("server") or "",
                "username": xt.get("username") or "",
                "password": xt.get("password") or "",
                "output": xt.get("output") or "ts",
                "selected_categories": bq.get("selected_categories") or [],
                "last_updated": "",
                "channel_count": 0,
            }]
    return base


def load_config():
    if not os.path.isfile(CONFIG_PATH):
        cfg = default_config()
        save_config(cfg)
        return cfg
    try:
        with io.open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return normalize_config(json.load(f))
    except Exception:
        return default_config()


def _to_utf8_bytes(val):
    if isinstance(val, bytes):
        return val
    try:
        return val.encode("utf-8", errors="ignore")
    except Exception:
        return str(val)


def save_config(cfg):
    cfg = normalize_config(cfg)
    parent = os.path.dirname(CONFIG_PATH)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    tmp = CONFIG_PATH + ".tmp"
    text = json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    with open(tmp, "wb") as f:
        f.write(_to_utf8_bytes(text))
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.rename(tmp, CONFIG_PATH)
    return cfg


def get_sources(cfg=None):
    if cfg is None:
        cfg = load_config()
    return list(cfg.get("sources") or [])


def upsert_source(entry):
    cfg = load_config()
    sources = cfg.get("sources") or []
    explicit_id = (entry.get("id") or "").strip()
    if not explicit_id:
        base_id = _slugify(entry.get("name"), "bouquet")
        existing_ids = set(s.get("id") for s in sources)
        sid = base_id
        counter = 2
        while sid in existing_ids:
            sid = "%s_%d" % (base_id, counter)
            counter += 1
    else:
        sid = explicit_id
    entry["id"] = sid
    entry.setdefault("last_updated", "")
    entry.setdefault("channel_count", 0)
    entry.setdefault("output", "ts")
    entry.setdefault("role", "primary")
    if entry.get("role") not in ("primary", "backup"):
        entry["role"] = "primary"
    entry.setdefault("selected_categories", [])
    updated = False
    for i, item in enumerate(sources):
        if item.get("id") == sid:
            # Keep existing password if left blank on edit
            if not entry.get("password") and item.get("password"):
                entry["password"] = item["password"]
            sources[i] = entry
            updated = True
            break
    if not updated:
        sources.append(entry)
    cfg["sources"] = sources
    save_config(cfg)
    return entry


def delete_source(source_id):
    cfg = load_config()
    cfg["sources"] = [s for s in (cfg.get("sources") or []) if s.get("id") != source_id]
    save_config(cfg)
    try:
        remove_channel_cache(source_id)
    except Exception:
        pass
    return cfg


def sync_cron_job(cfg):
    sched = cfg.get("schedule", {})
    interval_map = {
        "6h": "0 */6 * * *",
        "12h": "0 */12 * * *",
        "24h": "30 4 * * *",
        "weekly": "0 5 * * 1",
    }
    cron_expr = interval_map.get(sched.get("interval"), sched.get("cron") or "30 4 * * *")
    sched["cron"] = cron_expr
    cron_dir = os.path.dirname(CRON_FILE)
    try:
        if not os.path.isdir(cron_dir):
            os.makedirs(cron_dir)
        lines = []
        if os.path.isfile(CRON_FILE):
            with open(CRON_FILE, "r") as f:
                lines = [l.rstrip("\n") for l in f if "MizouIPTVBouquet" not in l]
        if sched.get("enabled", True):
            py_bin = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else "python"
            lines.append("%s %s -m Plugins.Extensions.MizouIPTVBouquet.converter >> /tmp/mizou_iptv.log 2>&1" % (cron_expr, py_bin))
        with open(CRON_FILE, "w") as f:
            f.write("\n".join([l for l in lines if l.strip()]) + "\n")
        return True
    except Exception:
        return False


def _log(msg):
    try:
        with io.open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(u"[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _normalize_http(url):
    u = (url or "").strip().lstrip(u"\ufeff")
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.I):
        u = "http://" + u
    return u


def _normalize_xtream_base(raw):
    u = _normalize_http(raw)
    if not u:
        return ""
    try:
        p = urlparse(u)
        path = re.sub(r"/(player_api\.php|get\.php|xmltv\.php|panel_api\.php)$", "", (p.path or "").rstrip("/"), flags=re.I)
        return "%s://%s%s" % (p.scheme or "http", p.netloc, path.rstrip("/"))
    except Exception:
        u = re.sub(r"\?.*$", "", u)
        u = re.sub(r"/(player_api\.php|get\.php|xmltv\.php|panel_api\.php)$", "", u.rstrip("/"), flags=re.I)
        return u.rstrip("/")


def _decompress_if_gzip(raw, content_encoding=""):
    if not raw:
        return raw
    is_gz = ("gzip" in (content_encoding or "").lower()) or (len(raw) >= 2 and raw[0:2] == b"\x1f\x8b")
    if is_gz:
        try:
            return gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
        except Exception:
            pass
    return raw


def _decode_bytes(raw):
    if not isinstance(raw, bytes):
        return raw
    try:
        return raw.decode("utf-8-sig", errors="ignore")
    except Exception:
        try:
            return raw.decode("latin-1", errors="ignore")
        except Exception:
            return str(raw)


def _urlopen_compat(req, timeout=25):
    try:
        return urlopen(req, timeout=timeout)
    except Exception as exc:
        msg = str(exc).lower()
        if "ssl" in msg or "certificate" in msg or "verify" in msg:
            ctx = ssl._create_unverified_context()
            return urlopen(req, timeout=timeout, context=ctx)
        raise


def _fetch_via_cli(url, timeout=18):
    """Fallback downloader using curl/wget (handles older Enigma2 OpenSSL/urllib quirks)."""
    commands = [
        ["curl", "-sSLk", "--compressed", "-A", "VLC/3.0.18 LibVLC/3.0.18", "--max-time", str(timeout), url],
        ["wget", "-q", "--no-check-certificate", "-U", "VLC/3.0.18 LibVLC/3.0.18", "-T", str(timeout), "-O", "-", url],
    ]
    for cmd in commands:
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out, _err = proc.communicate()
            if proc.returncode == 0 and out and len(out) > 10:
                raw = _decompress_if_gzip(out, "")
                text = _decode_bytes(raw)
                if text and text.strip():
                    return text
        except Exception:
            continue
    return ""


def _fetch_text(url, timeout=15):
    last_err = None
    for ua in UA_LIST:
        try:
            req = Request(url, headers={
                "User-Agent": ua,
                "Accept": "*/*",
                "Accept-Encoding": "gzip, identity",
            })
            resp = _urlopen_compat(req, timeout=timeout)
            enc = ""
            try:
                enc = resp.headers.get("Content-Encoding", "") or ""
            except Exception:
                pass
            raw = _decompress_if_gzip(resp.read(), enc)
            text = _decode_bytes(raw)
            if text and text.strip():
                return text
        except Exception as exc:
            last_err = exc
            _log("urllib fetch warning (%s): %s" % (ua[:15], exc))
            continue

    # Automatic curl / wget fallback (fixes many Enigma2 HTTPS & IPTV panel blocks)
    cli_text = _fetch_via_cli(url, timeout=timeout)
    if cli_text:
        _log("CLI curl/wget fallback succeeded (%d bytes)" % len(cli_text))
        return cli_text

    if last_err is not None:
        raise last_err
    return ""


def _hash_sid(key, fallback):
    h = 5381
    for ch in key:
        h = ((h * 33) ^ ord(ch)) & 0xFFFFFFFF
    val = h & 0xFFFE
    return val if val != 0 else ((fallback % 0xFFFE) + 1)


def _build_ref(stype, key, order, ns_hex, onid_hex):
    sid = "%04X" % _hash_sid(key, order)
    tsid = "%04X" % (((order - 1) // 64) + 1)
    ns = (ns_hex or "EEEE0000").upper().rjust(8, "0")[:8]
    onid = (onid_hex or "1").upper()[:4]
    return "%s:0:1:%s:%s:%s:%s:0:0:0:" % (stype, sid, tsid, onid, ns)


def _extract_attr(header, attr, default=""):
    m = re.search(r'%s\s*=\s*"([^"]*)"' % attr, header, re.I)
    if m:
        return m.group(1).strip()
    m_single = re.search(r"%s\s*=\s*'([^']*)'" % attr, header, re.I)
    if m_single:
        return m_single.group(1).strip()
    m_unq = re.search(r"%s\s*=\s*([^\s,]+)" % attr, header, re.I)
    if m_unq:
        return m_unq.group(1).strip()
    return default


def _is_stream_url(line):
    return bool(re.match(r"^(https?|rtmp|rtsp|udp|mms)://", line, re.I))


def _parse_m3u(text):
    channels = []
    xmltv_url = ""
    header = None
    pending_group = ""
    order = 1
    clean_text = (text or "").lstrip(u"\ufeff")
    for raw in clean_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("#EXTM3U"):
            xmltv_url = _extract_attr(line, "url-tvg") or _extract_attr(line, "x-tvg-url")
            continue
        if upper.startswith("#EXTINF:"):
            header = line
            continue
        if upper.startswith("#EXTGRP:"):
            pending_group = line[8:].strip()
            continue
        if line.startswith("#"):
            continue
        if _is_stream_url(line):
            if header:
                after_comma = header.rsplit(",", 1)[-1].strip() if "," in header else ""
                tvg_name = _extract_attr(header, "tvg-name")
                tvg_id = _extract_attr(header, "tvg-id")
                name = after_comma or tvg_name or tvg_id or ("Channel %d" % order)
                group = _extract_attr(header, "group-title") or pending_group or "General"
                logo = _extract_attr(header, "tvg-logo")
            else:
                tail = line.split("/")[-1].split("?")[0]
                name = tail if (tail and len(tail) <= 40) else ("Channel %d" % order)
                group = pending_group or "General"
                tvg_id = ""
                logo = ""
            channels.append({
                "name": name,
                "group": group,
                "url": line,
                "tvg_id": tvg_id,
                "logo": logo,
                "order": order,
            })
            order += 1
            header = None
            pending_group = ""
    return channels, xmltv_url


def _fetch_xtream(src):
    raw_server = (src.get("server") or "").strip()
    raw_user = (src.get("username") or "").strip()
    raw_pass = (src.get("password") or "").strip()
    out = src.get("output") or "ts"

    # If user pasted a full M3U/get.php link into Server without user/pass
    if ("get.php" in raw_server.lower() or raw_server.lower().endswith((".m3u", ".m3u8"))) and not raw_user:
        m3u_text = _fetch_text(_normalize_http(raw_server))
        return _parse_m3u(m3u_text)

    base = _normalize_xtream_base(raw_server)
    if not base.startswith("http://") and not base.startswith("https://"):
        raise ValueError("Server URL must start with http:// or https://")
    user = quote(raw_user)
    pwd = quote(raw_pass)

    # Categories are optional: never abort channel loading if categories fail
    cat_map = {}
    try:
        cats_text = _fetch_text("%s/player_api.php?username=%s&password=%s&action=get_live_categories" % (base, user, pwd), timeout=15)
        cats_raw = json.loads(cats_text)
        if isinstance(cats_raw, dict):
            cats_raw = list(cats_raw.values())
        if isinstance(cats_raw, list):
            for c in cats_raw:
                if isinstance(c, dict) and c.get("category_id") is not None:
                    cat_map[str(c.get("category_id"))] = c.get("category_name") or "General"
    except Exception as exc:
        _log("categories optional fetch warning: %s" % exc)

    channels = []
    xmltv_url = "%s/xmltv.php?username=%s&password=%s" % (base, user, pwd)

    try:
        streams_text = _fetch_text("%s/player_api.php?username=%s&password=%s&action=get_live_streams" % (base, user, pwd), timeout=25)
        streams = json.loads(streams_text)
        if isinstance(streams, dict):
            streams = list(streams.values())
        if isinstance(streams, list):
            order = 1
            for s in streams:
                if not isinstance(s, dict):
                    continue
                sid = s.get("stream_id")
                if sid is None or str(sid) == "":
                    continue
                channels.append({
                    "name": s.get("name") or "Channel %d" % order,
                    "group": cat_map.get(str(s.get("category_id")), "General"),
                    "url": "%s/live/%s/%s/%s.%s" % (base, user, pwd, sid, out),
                    "tvg_id": s.get("epg_channel_id") or "",
                    "logo": s.get("stream_icon") or "",
                    "order": order,
                })
                order += 1
    except Exception as exc:
        _log("player_api streams warning, trying get.php fallback: %s" % exc)

    # Automatic fallback to M3U get.php when player_api.php returns 0 or fails
    if not channels:
        try:
            m3u_url = "%s/get.php?username=%s&password=%s&type=m3u_plus&output=%s" % (base, user, pwd, out)
            m3u_text = _fetch_text(m3u_url, timeout=25)
            fb_channels, fb_xmltv = _parse_m3u(m3u_text)
            if fb_channels:
                channels = fb_channels
                if fb_xmltv:
                    xmltv_url = fb_xmltv
                _log("get.php fallback succeeded: %d channels" % len(channels))
        except Exception as exc:
            _log("get.php fallback failed: %s" % exc)

    if not channels:
        raise ValueError("0 channels found from Xtream server (tried player_api.php and get.php). Check credentials or /tmp/mizou_iptv.log")

    return channels, xmltv_url


def _clean_bouquet_label(text):
    return re.sub(r"[\r\n]+", " ", (text or "")).strip()


def _atomic_write_utf8(path, content):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(_to_utf8_bytes(content))
    os.rename(tmp, path)


def _register_bouquets(filenames):
    existing = ""
    if os.path.isfile(BOUQUETS_TV):
        with open(BOUQUETS_TV, "rb") as f:
            existing = _decode_bytes(f.read())
    lines = [l for l in existing.splitlines() if l.strip()]
    changed = False
    for fn in filenames:
        entry = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % fn
        if entry not in lines:
            lines.append(entry)
            changed = True
    if changed:
        _atomic_write_utf8(BOUQUETS_TV, "\n".join(lines) + "\n")


def reload_enigma2_bouquets():
    """Reload only user bouquets (avoids slow full satellite reloadServicelist freeze)."""
    try:
        from enigma import eDVBDB
        db = eDVBDB.getInstance()
        db.reloadBouquets()
        return True
    except Exception:
        return False


def _update_single_source(src, cfg, defer_side_effects=True):
    mode = src.get("mode", "xtream")
    if mode == "xtream":
        channels, detected_xmltv = _fetch_xtream(src)
    else:
        m3u_url = _normalize_http(src.get("m3u_url") or "")
        if not m3u_url:
            raise ValueError("M3U URL is empty.")
        raw_m3u = _fetch_text(m3u_url)
        channels, detected_xmltv = _parse_m3u(raw_m3u)
        if not channels:
            _log("M3U returned 0 channels (bytes=%d)" % len(raw_m3u or ""))
            raise ValueError("M3U downloaded (%d bytes) but 0 playable channels found. Check /tmp/mizou_iptv.log" % len(raw_m3u or ""))

    selected_cats = {c["name"]: c.get("display_name", c["name"]) for c in (src.get("selected_categories") or []) if isinstance(c, dict)}
    if selected_cats:
        filtered = [c for c in channels if c["group"] in selected_cats]
        # Never wipe all channels if server renamed categories
        if filtered:
            channels = filtered
        else:
            _log("Category filter matched 0 channels; keeping all %d channels." % len(channels))

    bq = cfg.get("bouquet", {})
    stype = str(bq.get("stream_type", "4097"))
    ns_hex = bq.get("namespace_hex", "EEEE0000")
    onid_hex = bq.get("onid_hex", "1")
    slug = _slugify(src.get("id") or src.get("name"), "mizou_iptv")
    bname = _clean_bouquet_label(src.get("name") or "Mizou IPTV")
    layout = bq.get("layout", "single_marked")
    add_markers = bq.get("add_group_markers", True)

    # Dead stream auto-cleaner (fast sample or full probe with safety rail)
    cleaner_cfg = cfg.get("stream_cleaner", {})
    dead_removed = 0
    if cleaner_cfg.get("enabled", True) and cleaner_cfg.get("probe_mode", "sample") != "off":
        try:
            channels, dead_removed = clean_dead_streams(channels, cleaner_cfg, log_fn=_log)
        except Exception as exc:
            _log("dead stream cleaner warning: %s" % exc)

    grouped = {}
    for idx, ch in enumerate(channels, 1):
        ch["order"] = idx
        ch["name"] = _clean_bouquet_label(ch.get("name") or ("Channel %d" % idx))
        key = "%s|%d" % (ch.get("tvg_id") or ch["name"], idx)
        ch["stream_ref"] = _build_ref(stype, key, idx, ns_hex, onid_hex)
        ch["epg_ref"] = _build_ref("1", key, idx, ns_hex, onid_hex)
        gname = _clean_bouquet_label(selected_cats.get(ch["group"], ch["group"])) or "General"
        grouped.setdefault(gname, []).append(ch)

    written_bouquets = []
    if layout == "per_category":
        for gname, items in grouped.items():
            fn = "userbouquet.%s_%s.tv" % (slug, _slugify(gname))
            out_lines = ["#NAME %s - %s" % (bname, gname)]
            for ch in items:
                enc_url = ch["url"].replace(":", "%3a").replace(" ", "%20")
                out_lines.append("#SERVICE %s%s:%s" % (ch["stream_ref"], enc_url, ch["name"]))
                out_lines.append("#DESCRIPTION %s" % ch["name"])
            _atomic_write_utf8(os.path.join(ENIGMA2_DIR, fn), "\n".join(out_lines) + "\n")
            written_bouquets.append(fn)
    else:
        fn = "userbouquet.%s.tv" % slug
        out_lines = ["#NAME %s" % bname]
        for gname, items in grouped.items():
            if add_markers:
                out_lines.append("#SERVICE 1:64:0:0:0:0:0:0:0:0::-- %s --" % gname)
                out_lines.append("#DESCRIPTION -- %s --" % gname)
            for ch in items:
                enc_url = ch["url"].replace(":", "%3a").replace(" ", "%20")
                out_lines.append("#SERVICE %s%s:%s" % (ch["stream_ref"], enc_url, ch["name"]))
                out_lines.append("#DESCRIPTION %s" % ch["name"])
        _atomic_write_utf8(os.path.join(ENIGMA2_DIR, fn), "\n".join(out_lines) + "\n")
        written_bouquets.append(fn)

    _register_bouquets(written_bouquets)
    xmltv_url = cfg.get("epg_pro_mizou1984", {}).get("xmltv_url") or detected_xmltv or src.get("xmltv_url") or ""
    if detected_xmltv:
        src["xmltv_url"] = detected_xmltv
    write_epg_mappings(channels, slug, bname, xmltv_url, cfg)

    try:
        save_channel_cache(slug, src, channels)
    except Exception as exc:
        _log("channel cache save warning: %s" % exc)

    picon_cfg = cfg.get("picons", {})
    p_ok, p_fail = (0, 0)
    if picon_cfg.get("auto_download_on_update", True):
        if defer_side_effects:
            download_picons_async(channels, picon_cfg, max_seconds=25)
        else:
            p_ok, p_fail = download_picons(channels, picon_cfg, max_seconds=25)

    src["channel_count"] = len(channels)
    src["dead_removed"] = dead_removed
    src["last_updated"] = time.strftime("%Y-%m-%d %H:%M")
    return {
        "channels": len(channels),
        "bouquets": len(written_bouquets),
        "picons_ok": p_ok,
        "picons_fail": p_fail,
        "dead_removed": dead_removed,
        "xmltv_url": xmltv_url,
    }


def _write_bouquet_file(filename, content):
    _atomic_write_utf8(os.path.join(ENIGMA2_DIR, filename), content)


def rebuild_smart_bouquets(cfg=None, skip_reload=False, defer_side_effects=True):
    """Build Unified Fallback Bouquet + Smart Favorites Bouquet from cached servers."""
    if cfg is None:
        cfg = load_config()
    cache = load_channel_cache()
    sources = cfg.get("sources") or []
    bq = cfg.get("bouquet", {})
    stype = str(bq.get("stream_type", "4097"))
    ns_hex = bq.get("namespace_hex", "EEEE0000")
    onid_hex = bq.get("onid_hex", "1")
    created = []
    stats = {"unified": 0, "fallbacks": 0, "favorites": 0, "sqlite_synced": 0}

    def _ref_builder(key, order_num):
        return _build_ref(stype, key, order_num, ns_hex, onid_hex)

    def _epg_ref_builder(key, order_num):
        return _build_ref("1", key, order_num, ns_hex, onid_hex)

    def _best_xmltv_url():
        u = (cfg.get("epg_pro_mizou1984", {}).get("xmltv_url") or "").strip()
        if u:
            return u
        for s in sources:
            if s.get("xmltv_url"):
                return str(s.get("xmltv_url")).strip()
        return ""

    best_xmltv = _best_xmltv_url()
    cleaner_cfg = cfg.get("stream_cleaner", {})
    if cleaner_cfg.get("unified_fallback_enabled", True) and len(cache) >= 1:
        fn, cnt, fb_used, u_channels = build_unified_fallback_bouquet(
            sources, cache, cfg, _ref_builder, _epg_ref_builder, _write_bouquet_file, log_fn=_log
        )
        if fn and cnt > 0:
            created.append(fn)
            stats["unified"] = cnt
            stats["fallbacks"] = fb_used
            try:
                write_epg_mappings(
                    u_channels,
                    "mizou_unified_smart",
                    cleaner_cfg.get("unified_bouquet_name") or "Mizou Unified Smart",
                    best_xmltv,
                    cfg,
                )
                stats["sqlite_synced"] += cnt
            except Exception as exc:
                _log("unified sqlite sync warning: %s" % exc)

    fav_cfg = cfg.get("smart_favorites", {})
    if fav_cfg.get("enabled", True) and len(cache) >= 1:
        fn, cnt, f_channels = build_smart_favorites_bouquet(
            sources, cache, cfg, _ref_builder, _epg_ref_builder, _write_bouquet_file, log_fn=_log
        )
        if fn and cnt > 0:
            created.append(fn)
            stats["favorites"] = cnt
            try:
                write_epg_mappings(
                    f_channels,
                    "mizou_smart_favorites",
                    fav_cfg.get("bouquet_name") or "Mizou Smart Favorites",
                    best_xmltv,
                    cfg,
                )
                stats["sqlite_synced"] += cnt
            except Exception as exc:
                _log("favorites sqlite sync warning: %s" % exc)

    if created:
        _register_bouquets(created)
        if not skip_reload and cfg.get("schedule", {}).get("reload_bouquets", True):
            reload_enigma2_bouquets()
    if not skip_reload:
        trigger_epg_pro_refresh(cfg, background=defer_side_effects, xmltv_url=best_xmltv, log_fn=_log)
    return stats


def sync_epg_now(cfg=None, background=False):
    """Run direct XMLTV -> Enigma2 eEPGCache + Shared SQLite sync immediately."""
    if cfg is None:
        cfg = load_config()
    cache = load_channel_cache()
    channels = []
    for _sid, entry in cache.items():
        if isinstance(entry, dict):
            channels.extend(entry.get("channels") or [])
    xmltv_url = (cfg.get("epg_pro_mizou1984", {}).get("xmltv_url") or "").strip()
    if not xmltv_url:
        for s in (cfg.get("sources") or []):
            if s.get("xmltv_url"):
                xmltv_url = str(s.get("xmltv_url")).strip()
                break
            if s.get("mode") == "xtream" and s.get("server") and s.get("username"):
                base = _normalize_xtream_base(s.get("server"))
                xmltv_url = "%s/xmltv.php?username=%s&password=%s" % (
                    base, quote(s.get("username") or ""), quote(s.get("password") or "")
                )
                break
    if background:
        trigger_epg_pro_refresh(cfg, background=True, channels=channels, xmltv_url=xmltv_url, log_fn=_log)
        return {"ok": True, "background": True, "xmltv_url": xmltv_url}
    return sync_xmltv_to_epgcache(channels, xmltv_url, cfg, log_fn=_log)


def run_update(source_id=None, skip_reload=False, defer_side_effects=True):
    cfg = load_config()
    sources = cfg.get("sources") or []
    targets = [s for s in sources if s.get("id") == source_id] if source_id else sources
    if not targets:
        raise ValueError("No bouquet/server configured yet. Press Green or use PC Web Panel to add one.")

    totals = {"channels": 0, "bouquets": 0, "picons_ok": 0, "picons_fail": 0, "dead_removed": 0}
    last_xmltv = ""
    for src in targets:
        res = _update_single_source(src, cfg, defer_side_effects=defer_side_effects)
        for k in totals:
            totals[k] += res.get(k, 0)
        if res.get("xmltv_url"):
            last_xmltv = res.get("xmltv_url")

    save_config(cfg)
    try:
        smart_stats = rebuild_smart_bouquets(cfg, skip_reload=True, defer_side_effects=defer_side_effects)
        totals["unified"] = smart_stats.get("unified", 0)
        totals["fallbacks"] = smart_stats.get("fallbacks", 0)
        totals["favorites"] = smart_stats.get("favorites", 0)
    except Exception as exc:
        _log("smart bouquets rebuild warning: %s" % exc)
        totals["unified"] = 0
        totals["fallbacks"] = 0
        totals["favorites"] = 0

    if not skip_reload and cfg.get("schedule", {}).get("reload_bouquets", True):
        reload_enigma2_bouquets()
    trigger_epg_pro_refresh(cfg, background=defer_side_effects, xmltv_url=last_xmltv, log_fn=_log)
    return totals


if __name__ == "__main__":
    print("[MizouIPTVBouquet] Updated:", run_update())
