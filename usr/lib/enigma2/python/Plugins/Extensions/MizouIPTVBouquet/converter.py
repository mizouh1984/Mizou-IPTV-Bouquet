# -*- coding: utf-8 -*-
"""
Mizou IPTV Bouquet Converter & Multi-Bouquet Updater Engine
Python 2/3 compatible for OpenATV, OpenPLi, Pure2, OpenViX, BlackHole.
"""
from __future__ import print_function
import io
import json
import os
import re
import time

try:
    from urllib.request import Request, urlopen
    from urllib.parse import quote
except ImportError:
    from urllib2 import Request, urlopen
    from urllib import quote

from .epg_bridge import write_epg_mappings, trigger_epg_pro_refresh
from .picon_downloader import download_picons

CONFIG_PATH = "/etc/enigma2/mizou_iptv_config.json"
BOUQUETS_TV = "/etc/enigma2/bouquets.tv"
ENIGMA2_DIR = "/etc/enigma2"
CRON_FILE = "/etc/cron/crontabs/root"
UA = "Mozilla/5.0 (Enigma2; MizouIPTVBouquet/2.0)"


def default_config():
    return {
        "plugin": "MizouIPTVBouquet",
        "version": "2.0.0",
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
    }


def _slugify(text, default="mizou_iptv"):
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:32]
    return s or default


def normalize_config(cfg):
    base = default_config()
    if not isinstance(cfg, dict):
        return base
    for key in ("bouquet", "epg_pro_mizou1984", "picons", "schedule", "web_server"):
        if isinstance(cfg.get(key), dict):
            base[key].update(cfg[key])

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


def save_config(cfg):
    cfg = normalize_config(cfg)
    parent = os.path.dirname(CONFIG_PATH)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    tmp = CONFIG_PATH + ".tmp"
    text = json.dumps(cfg, indent=2, ensure_ascii=False)
    try:
        data = text.decode("utf-8") if hasattr(text, "decode") else text
    except Exception:
        data = text
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write(data + u"\n")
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
    sid = entry.get("id") or _slugify(entry.get("name"), "bouquet_%d" % (len(sources) + 1))
    entry["id"] = sid
    entry.setdefault("last_updated", "")
    entry.setdefault("channel_count", 0)
    entry.setdefault("output", "ts")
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


def _fetch_text(url, timeout=20):
    req = Request(url, headers={"User-Agent": UA})
    resp = urlopen(req, timeout=timeout)
    raw = resp.read()
    try:
        return raw.decode("utf-8", errors="ignore")
    except Exception:
        return str(raw)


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
    m = re.search(r'%s="([^"]*)"' % attr, header, re.I)
    if m:
        return m.group(1).strip()
    m_single = re.search(r"%s='([^']*)'" % attr, header, re.I)
    if m_single:
        return m_single.group(1).strip()
    return default


def _parse_m3u(text):
    channels = []
    xmltv_url = ""
    header = None
    order = 1
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTM3U"):
            xmltv_url = _extract_attr(line, "url-tvg") or _extract_attr(line, "x-tvg-url")
            continue
        if line.startswith("#EXTINF:"):
            header = line
            continue
        if line.startswith("#"):
            continue
        if header and (line.startswith("http://") or line.startswith("https://")):
            name = header.split(",", 1)[-1].strip() if "," in header else "Channel %d" % order
            channels.append({
                "name": name,
                "group": _extract_attr(header, "group-title", "General") or "General",
                "url": line,
                "tvg_id": _extract_attr(header, "tvg-id"),
                "logo": _extract_attr(header, "tvg-logo"),
                "order": order,
            })
            order += 1
            header = None
    return channels, xmltv_url


def _fetch_xtream(src):
    base = (src.get("server") or "").strip().rstrip("/")
    user = quote((src.get("username") or "").strip())
    pwd = quote((src.get("password") or "").strip())
    out = src.get("output") or "ts"
    if not base.startswith("http://") and not base.startswith("https://"):
        raise ValueError("Server URL must start with http:// or https://")
    cats_raw = json.loads(_fetch_text("%s/player_api.php?username=%s&password=%s&action=get_live_categories" % (base, user, pwd)))
    cat_map = {str(c.get("category_id")): c.get("category_name", "General") for c in cats_raw}
    streams = json.loads(_fetch_text("%s/player_api.php?username=%s&password=%s&action=get_live_streams" % (base, user, pwd)))
    channels = []
    order = 1
    for s in streams:
        sid = s.get("stream_id")
        if not sid:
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
    xmltv_url = "%s/xmltv.php?username=%s&password=%s" % (base, user, pwd)
    return channels, xmltv_url


def _register_bouquets(filenames):
    existing = ""
    if os.path.isfile(BOUQUETS_TV):
        with open(BOUQUETS_TV, "r") as f:
            existing = f.read()
    lines = [l for l in existing.splitlines() if l.strip()]
    changed = False
    for fn in filenames:
        entry = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "%s" ORDER BY bouquet' % fn
        if entry not in lines:
            lines.append(entry)
            changed = True
    if changed:
        with open(BOUQUETS_TV, "w") as f:
            f.write("\n".join(lines) + "\n")


def reload_enigma2_bouquets():
    try:
        from enigma import eDVBDB
        db = eDVBDB.getInstance()
        db.reloadServicelist()
        db.reloadBouquets()
        return True
    except Exception:
        return False


def _update_single_source(src, cfg):
    mode = src.get("mode", "xtream")
    if mode == "xtream":
        channels, detected_xmltv = _fetch_xtream(src)
    else:
        m3u_url = (src.get("m3u_url") or "").strip()
        if not m3u_url.startswith("http://") and not m3u_url.startswith("https://"):
            raise ValueError("M3U URL must start with http:// or https://")
        channels, detected_xmltv = _parse_m3u(_fetch_text(m3u_url))

    selected_cats = {c["name"]: c.get("display_name", c["name"]) for c in (src.get("selected_categories") or []) if isinstance(c, dict)}
    if selected_cats:
        channels = [c for c in channels if c["group"] in selected_cats]

    bq = cfg.get("bouquet", {})
    stype = str(bq.get("stream_type", "4097"))
    ns_hex = bq.get("namespace_hex", "EEEE0000")
    onid_hex = bq.get("onid_hex", "1")
    slug = _slugify(src.get("id") or src.get("name"), "mizou_iptv")
    bname = src.get("name") or "Mizou IPTV"
    layout = bq.get("layout", "single_marked")
    add_markers = bq.get("add_group_markers", True)

    grouped = {}
    for ch in channels:
        key = "%s|%d" % (ch.get("tvg_id") or ch.get("name"), ch["order"])
        ch["stream_ref"] = _build_ref(stype, key, ch["order"], ns_hex, onid_hex)
        ch["epg_ref"] = _build_ref("1", key, ch["order"], ns_hex, onid_hex)
        gname = selected_cats.get(ch["group"], ch["group"])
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
            with io.open(os.path.join(ENIGMA2_DIR, fn), "w", encoding="utf-8") as f:
                f.write((u"\n".join(out_lines) + u"\n"))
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
        with io.open(os.path.join(ENIGMA2_DIR, fn), "w", encoding="utf-8") as f:
            f.write((u"\n".join(out_lines) + u"\n"))
        written_bouquets.append(fn)

    _register_bouquets(written_bouquets)
    xmltv_url = cfg.get("epg_pro_mizou1984", {}).get("xmltv_url") or detected_xmltv
    write_epg_mappings(channels, slug, bname, xmltv_url, cfg)

    picon_cfg = cfg.get("picons", {})
    p_ok, p_fail = (0, 0)
    if picon_cfg.get("auto_download_on_update", True):
        p_ok, p_fail = download_picons(channels, picon_cfg)

    src["channel_count"] = len(channels)
    src["last_updated"] = time.strftime("%Y-%m-%d %H:%M")
    return {"channels": len(channels), "bouquets": len(written_bouquets), "picons_ok": p_ok, "picons_fail": p_fail}


def run_update(source_id=None):
    cfg = load_config()
    sources = cfg.get("sources") or []
    targets = [s for s in sources if s.get("id") == source_id] if source_id else sources
    if not targets:
        raise ValueError("No bouquet/server configured yet. Press Green or use PC Web Panel to add one.")

    totals = {"channels": 0, "bouquets": 0, "picons_ok": 0, "picons_fail": 0}
    for src in targets:
        res = _update_single_source(src, cfg)
        for k in totals:
            totals[k] += res[k]

    save_config(cfg)
    if cfg.get("schedule", {}).get("reload_bouquets", True):
        reload_enigma2_bouquets()
    trigger_epg_pro_refresh(cfg)
    return totals


if __name__ == "__main__":
    print("[MizouIPTVBouquet] Updated:", run_update())
