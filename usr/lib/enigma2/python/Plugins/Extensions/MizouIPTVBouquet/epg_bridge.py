# -*- coding: utf-8 -*-
"""
EPG Pro Mizou1984 + EPG Translator AI mizou1984 Bridge Module (v2.1.2)
- Links generated IPTV bouquets via XML (channels.xml / sources.xml) with BOTH
  stream_ref (4097/5002) and epg_ref (1:0:1) so Enigma2 IPTV channels always match
- Downloads XMLTV feeds (.xml or .xml.gz) and imports events directly into
  Enigma2 eEPGCache so EPG shows immediately when opening channels
- Syncs channels, EPG events, posters, and translated titles via a shared SQLite DB
- Triggers automatic EPG refresh & AI translation after bouquet updates
"""
from __future__ import print_function
import calendar
import gzip
import io
import json
import os
import re
import ssl
import time
import xml.etree.ElementTree as ET
import xml.sax.saxutils as saxutils

try:
    import sqlite3
except ImportError:
    sqlite3 = None

try:
    from urllib.request import Request, urlopen
except ImportError:
    from urllib2 import Request, urlopen

KNOWN_EPG_PATHS = [
    "/etc/enigma2/epgpro",
    "/etc/enigma2/epgpro",
    "/etc/epgimport",
    "/usr/lib/enigma2/python/Plugins/Extensions/EPGProMizou1984/sources",
]

KNOWN_PLUGIN_DIRS = [
    "/usr/lib/enigma2/python/Plugins/Extensions/EPGProMizou1984",
    "/usr/lib/enigma2/python/Plugins/Extensions/EPGProMizou1984",
    "/usr/lib/enigma2/python/Plugins/Extensions/epgpromizou1984",
    "/usr/lib/enigma2/python/Plugins/Extensions/EPGImport",
]

KNOWN_TRANSLATOR_DIRS = [
    "/usr/lib/enigma2/python/Plugins/Extensions/EPGTranslatorAIMizou1984",
    "/usr/lib/enigma2/python/Plugins/Extensions/EPGTranslatorAIMizou1984",
    "/usr/lib/enigma2/python/Plugins/Extensions/epgtranslatoraimizou1984",
    "/usr/lib/enigma2/python/Plugins/Extensions/EPGTranslatorAI",
]

DEFAULT_SHARED_SQLITE = "/etc/enigma2/epgpro/mizou_epg_bridge.db"
EPG_STATUS_PATH = "/etc/enigma2/mizou_epg_status.json"
CHANNEL_CACHE_PATH = "/etc/enigma2/mizou_iptv_channels_cache.json"
MAX_XMLTV_BYTES = 40 * 1024 * 1024
UA = "Mozilla/5.0 (Enigma2; MizouIPTVBouquet/2.1.2)"

KNOWN_SQLITE_PATHS = [
    DEFAULT_SHARED_SQLITE,
    "/etc/enigma2/epgpro/mizou_epg_bridge.db",
    "/etc/enigma2/mizou_epg_bridge.db",
]


def _save_epg_status(status_dict):
    try:
        parent = os.path.dirname(EPG_STATUS_PATH)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        tmp = EPG_STATUS_PATH + ".tmp"
        with open(tmp, "w") as f:
            f.write(json.dumps(status_dict, indent=2))
        os.rename(tmp, EPG_STATUS_PATH)
    except Exception:
        pass


def get_last_epg_status():
    if not os.path.isfile(EPG_STATUS_PATH):
        return {}
    try:
        with open(EPG_STATUS_PATH, "r") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def detect_epg_dirs():
    found = []
    for path in KNOWN_EPG_PATHS:
        if path and os.path.isdir(path) and path not in found:
            found.append(path)
    if not found:
        primary = "/etc/enigma2/epgpro"
        try:
            os.makedirs(primary)
        except Exception:
            pass
        found.append(primary)
    return found


def resolve_shared_sqlite_path(cfg):
    epg_cfg = cfg.get("epg_pro_mizou1984", {}) if isinstance(cfg, dict) else {}
    configured = (epg_cfg.get("shared_sqlite_path") or "").strip()
    if configured:
        return configured
    for p in KNOWN_SQLITE_PATHS:
        if p and os.path.isfile(p):
            return p
    return DEFAULT_SHARED_SQLITE


def normalize_epg_id(name):
    cleaned = re.sub(r"\b(4k|uhd|fhd|hd|sd|hevc|h265|h264|raw|50fps|60fps|vip|backup)\b", "", name or "", flags=re.I)
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "", cleaned).lower()
    return "%s.mizou" % cleaned if cleaned else ""


def _normalize_match_key(name):
    text = (name or "").lower()
    text = re.sub(r"^\s*(ar|arab|arabic|en|uk|us|fr|es|de|it|tr|pt|vip|low|hq|sd|hd|fhd|uhd|4k)\s*[:|\-\]]+\s*", "", text)
    text = re.sub(r"\b(4k|uhd|fhd|hd|sd|hevc|h265|h264|raw|50fps|60fps|vip|backup|multi|sub|tv|channel)\b", "", text)
    text = re.sub(r"[^a-z0-9\u0600-\u06ff]+", "", text)
    return text


def _init_shared_db(conn):
    cur = conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode=WAL;")
    except Exception:
        pass
    cur.execute(
        "CREATE TABLE IF NOT EXISTS meta ("
        "key TEXT PRIMARY KEY, "
        "value TEXT, "
        "updated_at INTEGER"
        ")"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS channels_map ("
        "epg_id TEXT NOT NULL, "
        "bouquet_slug TEXT NOT NULL, "
        "service_ref TEXT NOT NULL, "
        "stream_ref TEXT, "
        "channel_name TEXT, "
        "group_name TEXT, "
        "logo_url TEXT, "
        "poster_url TEXT, "
        "xmltv_url TEXT, "
        "updated_at INTEGER, "
        "PRIMARY KEY (bouquet_slug, service_ref)"
        ")"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_map_epg_id ON channels_map(epg_id)"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS posters ("
        "epg_id TEXT PRIMARY KEY, "
        "poster_url TEXT, "
        "local_path TEXT, "
        "source TEXT, "
        "updated_at INTEGER"
        ")"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS epg_translations ("
        "epg_id TEXT NOT NULL, "
        "target_lang TEXT NOT NULL, "
        "original_title TEXT NOT NULL, "
        "translated_title TEXT, "
        "translated_desc TEXT, "
        "updated_at INTEGER, "
        "PRIMARY KEY (epg_id, target_lang, original_title)"
        ")"
    )
    cur.execute(
        "CREATE TABLE IF NOT EXISTS epg_events ("
        "epg_id TEXT NOT NULL, "
        "service_ref TEXT NOT NULL, "
        "start_ts INTEGER NOT NULL, "
        "stop_ts INTEGER NOT NULL, "
        "title TEXT, "
        "short_desc TEXT, "
        "translated_title TEXT, "
        "updated_at INTEGER, "
        "PRIMARY KEY (service_ref, start_ts)"
        ")"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_epg_events_epg_id ON epg_events(epg_id)"
    )
    conn.commit()


def lookup_shared_sqlite_enrichment(channels, cfg):
    """Pull known posters and translated titles from the shared SQLite DB onto channels."""
    epg_cfg = cfg.get("epg_pro_mizou1984", {}) if isinstance(cfg, dict) else {}
    if sqlite3 is None or not epg_cfg.get("shared_sqlite_enabled", True):
        return 0
    if not epg_cfg.get("pull_posters", True):
        return 0
    db_path = resolve_shared_sqlite_path(cfg)
    if not db_path or not os.path.isfile(db_path):
        return 0

    enriched = 0
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        cur = conn.cursor()
        posters_map = {}
        try:
            cur.execute("SELECT epg_id, poster_url, local_path FROM posters")
            for row in cur.fetchall():
                eid, purl, lpath = row[0], row[1] or "", row[2] or ""
                if eid and (purl or lpath):
                    posters_map[eid] = (purl, lpath)
        except Exception:
            pass

        tr_counts = {}
        try:
            target_lang = (cfg.get("epg_translator_ai", {}) or {}).get("target_lang", "ar") or "ar"
            cur.execute(
                "SELECT epg_id, COUNT(*) FROM epg_translations WHERE target_lang = ? GROUP BY epg_id",
                (target_lang,),
            )
            for row in cur.fetchall():
                if row[0]:
                    tr_counts[row[0]] = int(row[1] or 0)
        except Exception:
            pass

        fallback_norm = epg_cfg.get("fallback_to_normalized_name", True)
        for ch in channels:
            epg_id = (ch.get("tvg_id") or "").strip()
            if not epg_id and fallback_norm:
                epg_id = normalize_epg_id(ch.get("name", ""))
            if not epg_id:
                continue
            changed = False
            if epg_id in posters_map:
                purl, lpath = posters_map[epg_id]
                if purl and not ch.get("poster_url"):
                    ch["poster_url"] = purl
                    changed = True
                if purl and not ch.get("logo"):
                    ch["logo"] = purl
                    changed = True
                if lpath:
                    ch["poster_local_path"] = lpath
                    changed = True
            if epg_id in tr_counts:
                ch["translated_programs"] = tr_counts[epg_id]
                changed = True
            if changed:
                enriched += 1
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return enriched


def sync_shared_sqlite(channels, slug, bouquet_name, xmltv_url, cfg):
    """Sync channel mappings and pull posters/translations with the shared SQLite bridge."""
    epg_cfg = cfg.get("epg_pro_mizou1984", {}) if isinstance(cfg, dict) else {}
    if sqlite3 is None or not epg_cfg.get("shared_sqlite_enabled", True):
        return None
    db_path = resolve_shared_sqlite_path(cfg)
    db_dir = os.path.dirname(db_path)
    if db_dir and not os.path.isdir(db_dir):
        try:
            os.makedirs(db_dir)
        except Exception:
            return None

    ref_mode = epg_cfg.get("ref_mode", "1_0_1")
    fallback_norm = epg_cfg.get("fallback_to_normalized_name", True)
    pull_posters = epg_cfg.get("pull_posters", True)
    now_ts = int(time.time())
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        _init_shared_db(conn)
        cur = conn.cursor()

        existing_posters = {}
        if pull_posters:
            cur.execute("SELECT epg_id, poster_url, local_path FROM posters")
            for row in cur.fetchall():
                if row[0]:
                    existing_posters[row[0]] = (row[1] or "", row[2] or "")

        rows = []
        poster_rows = []
        for ch in channels:
            epg_id = (ch.get("tvg_id") or "").strip()
            if not epg_id and fallback_norm:
                epg_id = normalize_epg_id(ch.get("name", ""))
            if not epg_id:
                continue
            sref = (ch.get("epg_ref") if ref_mode == "1_0_1" else ch.get("stream_ref")) or ""
            stream_ref = ch.get("stream_ref") or ""
            logo = ch.get("logo") or ""
            poster_url = ch.get("poster_url") or logo
            if pull_posters and epg_id in existing_posters:
                ep_url, ep_local = existing_posters[epg_id]
                if ep_url:
                    poster_url = ep_url
                    ch["poster_url"] = ep_url
                    if not ch.get("logo"):
                        ch["logo"] = ep_url
                if ep_local:
                    ch["poster_local_path"] = ep_local

            rows.append((
                epg_id,
                slug,
                sref,
                stream_ref,
                ch.get("name") or "",
                ch.get("group") or "",
                logo,
                poster_url,
                xmltv_url or "",
                now_ts,
            ))
            if poster_url and epg_id not in existing_posters:
                poster_rows.append((epg_id, poster_url, "", "mizou_iptv", now_ts))

        cur.execute("DELETE FROM channels_map WHERE bouquet_slug = ?", (slug,))
        if rows:
            cur.executemany(
                "INSERT OR REPLACE INTO channels_map "
                "(epg_id, bouquet_slug, service_ref, stream_ref, channel_name, group_name, logo_url, poster_url, xmltv_url, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        if poster_rows:
            cur.executemany(
                "INSERT OR IGNORE INTO posters "
                "(epg_id, poster_url, local_path, source, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                poster_rows,
            )

        meta_items = [
            ("last_sync_plugin", "MizouIPTVBouquet", now_ts),
            ("last_sync_bouquet", bouquet_name or slug, now_ts),
            ("last_sync_at", str(now_ts), now_ts),
            ("last_sync_channels", str(len(rows)), now_ts),
            ("target_lang", (cfg.get("epg_translator_ai", {}) or {}).get("target_lang", "ar") or "ar", now_ts),
        ]
        cur.executemany(
            "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
            meta_items,
        )
        conn.commit()
        return db_path
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _write_translator_sync_manifest(slug, bouquet_name, db_path, cfg, channel_count):
    tr_cfg = cfg.get("epg_translator_ai", {}) if isinstance(cfg, dict) else {}
    if not tr_cfg.get("enabled", True):
        return None
    target_dirs = detect_epg_dirs()
    payload = {
        "source_plugin": "MizouIPTVBouquet",
        "bouquet_slug": slug,
        "bouquet_name": bouquet_name,
        "shared_sqlite_path": db_path or resolve_shared_sqlite_path(cfg),
        "target_lang": tr_cfg.get("target_lang", "ar") or "ar",
        "channel_count": int(channel_count or 0),
        "updated_at": int(time.time()),
    }
    raw = json.dumps(payload, indent=2)
    written = None
    for d in target_dirs:
        p = os.path.join(d, "epg_translator_sync.json")
        try:
            with open(p, "w") as f:
                f.write(raw)
            written = p
        except Exception:
            pass
    return written


def write_epg_mappings(channels, slug, bouquet_name, xmltv_url, cfg):
    epg_cfg = cfg.get("epg_pro_mizou1984", {})
    if not epg_cfg.get("enabled", True):
        return []

    lookup_shared_sqlite_enrichment(channels, cfg)

    target_dirs = detect_epg_dirs()
    written = []
    source_name = epg_cfg.get("source_name") or (bouquet_name + " (Mizou1984)")
    ref_mode = epg_cfg.get("ref_mode", "1_0_1")
    fallback_norm = epg_cfg.get("fallback_to_normalized_name", True)

    xml_channels = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<!-- Auto-generated for EPG Pro Mizou1984 + EPGImport (dual refs) -->',
        '<channels>',
    ]
    for ch in channels:
        epg_id = (ch.get("tvg_id") or "").strip()
        if not epg_id and fallback_norm:
            epg_id = normalize_epg_id(ch.get("name", ""))
        if not epg_id:
            continue
        stream_ref = (ch.get("stream_ref") or "").strip()
        epg_ref = (ch.get("epg_ref") or "").strip()
        # Always include BOTH stream_ref (4097/5002) and epg_ref (1:0:1) so EPG matches on every image
        refs = []
        primary = epg_ref if ref_mode == "1_0_1" else stream_ref
        for candidate in (stream_ref, primary, epg_ref):
            if candidate and candidate not in refs:
                refs.append(candidate)
        name = ch.get("name", "")
        safe_name = saxutils.escape(name).replace("--", "-")
        for ref in refs:
            xml_channels.append(
                '  <channel id=%s>%s</channel> <!-- %s -->' % (
                    saxutils.quoteattr(epg_id),
                    saxutils.escape(ref),
                    safe_name,
                )
            )
    xml_channels.append('</channels>')
    channels_content = "\n".join(xml_channels) + "\n"

    sources_content = "\n".join([
        '<?xml version="1.0" encoding="utf-8"?>',
        '<sources>',
        '  <sourcecat sourcecatname=%s>' % saxutils.quoteattr("EPG Pro Mizou1984 - " + bouquet_name),
        '    <source type="gen_xmltv" nocheck="1" channels="%s.channels.xml">' % slug,
        '      <description>%s</description>' % saxutils.escape(source_name),
        '      <url>%s</url>' % saxutils.escape(xmltv_url or ""),
        '    </source>',
        '  </sourcecat>',
        '</sources>',
        '',
    ])

    for d in target_dirs:
        ch_path = os.path.join(d, "%s.channels.xml" % slug)
        src_path = os.path.join(d, "%s.sources.xml" % slug)
        try:
            with open(ch_path, "w") as f:
                f.write(channels_content)
            with open(src_path, "w") as f:
                f.write(sources_content)
            written.extend([ch_path, src_path])
        except Exception:
            pass

    db_path = sync_shared_sqlite(channels, slug, bouquet_name, xmltv_url, cfg)
    if db_path:
        written.append(db_path)

    manifest_path = _write_translator_sync_manifest(slug, bouquet_name, db_path, cfg, len(channels))
    if manifest_path:
        written.append(manifest_path)

    return written


def _parse_xmltv_time(raw):
    if not raw:
        return 0
    m = re.match(r"^(\d{14})(?:\s*([+-])(\d{2})(\d{2}))?", raw.strip())
    if not m:
        m = re.match(r"^(\d{12})", raw.strip())
        if not m:
            return 0
        dt = time.strptime(m.group(1), "%Y%m%d%H%M")
        return int(calendar.timegm(dt))
    dt = time.strptime(m.group(1), "%Y%m%d%H%M%S")
    ts = int(calendar.timegm(dt))
    if m.group(2):
        offset = int(m.group(3)) * 3600 + int(m.group(4)) * 60
        if m.group(2) == "+":
            ts -= offset
        else:
            ts += offset
    return ts


def _fetch_xmltv_bytes(url, timeout=25):
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        return b""
    req = Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip, identity"})
    ctx = None
    try:
        ctx = ssl._create_unverified_context()
    except Exception:
        ctx = None
    try:
        resp = urlopen(req, timeout=timeout, context=ctx) if ctx is not None else urlopen(req, timeout=timeout)
    except TypeError:
        resp = urlopen(req, timeout=timeout)
    data = resp.read(MAX_XMLTV_BYTES)
    if not data:
        return b""
    # Auto-detect gzip by magic header or Content-Encoding
    enc = ""
    try:
        enc = (resp.headers.get("Content-Encoding") or "").lower()
    except Exception:
        enc = ""
    if (len(data) >= 2 and data[:2] == b"\x1f\x8b") or "gzip" in enc:
        try:
            data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_XMLTV_BYTES)
        except Exception:
            pass
    return data


def _load_translations_map(cfg):
    tr_map = {}
    if sqlite3 is None:
        return tr_map
    db_path = resolve_shared_sqlite_path(cfg)
    if not db_path or not os.path.isfile(db_path):
        return tr_map
    target_lang = (cfg.get("epg_translator_ai", {}) or {}).get("target_lang", "ar") or "ar"
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        cur = conn.cursor()
        cur.execute(
            "SELECT epg_id, original_title, translated_title, translated_desc "
            "FROM epg_translations WHERE target_lang = ?",
            (target_lang,),
        )
        for eid, orig, ttitle, tdesc in cur.fetchall():
            if eid and orig and ttitle:
                tr_map[(eid.lower(), orig.strip().lower())] = (ttitle, tdesc or "")
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return tr_map


def _push_to_enigma2_epgcache(events_by_ref, log_fn=None):
    """Push parsed events directly into Enigma2 eEPGCache if running inside Enigma2."""
    if not events_by_ref:
        return 0
    try:
        from enigma import eEPGCache
    except Exception:
        return 0

    epgcache = None
    try:
        epgcache = eEPGCache.getInstance()
    except Exception:
        return 0
    if epgcache is None:
        return 0

    pushed = 0
    for ref, ev_list in events_by_ref.items():
        if not ref or not ev_list:
            continue
        # Ensure service ref ends with ":" for Enigma2 importEvents
        clean_ref = ref if ref.endswith(":") else (ref + ":")
        tuples_v1 = []
        tuples_v2 = []
        for idx, ev in enumerate(ev_list):
            eid = int(ev.get("event_id") or (ev["start_ts"] & 0xFFFF) or (idx + 1))
            start_ts = int(ev["start_ts"])
            duration = max(60, int(ev["stop_ts"] - ev["start_ts"]))
            title = ev.get("title") or ""
            short_d = ev.get("short_desc") or ""
            ext_d = ev.get("ext_desc") or short_d
            tuples_v1.append((start_ts, duration, title, short_d, ext_d, 0))
            tuples_v2.append((eid, start_ts, duration, title, short_d, ext_d))
        ok = False
        if hasattr(epgcache, "importEvent"):
            try:
                epgcache.importEvent(clean_ref, tuples_v1)
                pushed += len(tuples_v1)
                ok = True
            except Exception:
                pass
        if not ok and hasattr(epgcache, "importEvents"):
            try:
                epgcache.importEvents([clean_ref], tuples_v2)
                pushed += len(tuples_v2)
                ok = True
            except Exception:
                pass
        if not ok and hasattr(epgcache, "importEvents"):
            try:
                epgcache.importEvents(clean_ref, tuples_v1)
                pushed += len(tuples_v1)
                ok = True
            except Exception:
                pass
    try:
        if hasattr(epgcache, "save"):
            epgcache.save()
    except Exception:
        pass
    if log_fn:
        log_fn("eEPGCache import finished: %d events pushed" % pushed)
    return pushed


def _load_cached_channels_for_epg():
    if not os.path.isfile(CHANNEL_CACHE_PATH):
        return []
    out = []
    try:
        with open(CHANNEL_CACHE_PATH, "r") as f:
            cache = json.load(f)
        if isinstance(cache, dict):
            for _sid, entry in cache.items():
                if isinstance(entry, dict):
                    out.extend(entry.get("channels") or [])
    except Exception:
        pass
    return out


def _resolve_xmltv_urls(cfg, explicit_url=""):
    urls = []
    if explicit_url and explicit_url.startswith(("http://", "https://")):
        urls.append(explicit_url.strip())
    cfg_url = ((cfg.get("epg_pro_mizou1984", {}) or {}).get("xmltv_url") or "").strip()
    if cfg_url and cfg_url.startswith(("http://", "https://")) and cfg_url not in urls:
        urls.append(cfg_url)
    for src in (cfg.get("sources") or []):
        if not isinstance(src, dict):
            continue
        su = (src.get("xmltv_url") or "").strip()
        if su and su.startswith(("http://", "https://")) and su not in urls:
            urls.append(su)
        elif src.get("mode") == "xtream" and src.get("server") and src.get("username"):
            base = src.get("server").rstrip("/")
            if not base.startswith(("http://", "https://")):
                base = "http://" + base
            cand = "%s/xmltv.php?username=%s&password=%s" % (
                base,
                src.get("username"),
                src.get("password") or "",
            )
            if cand not in urls:
                urls.append(cand)
    return urls


def sync_xmltv_to_epgcache(channels, xmltv_url, cfg, log_fn=None, raw_xml_bytes=None):
    """Fetch XMLTV (or use raw_xml_bytes), match by tvg_id OR channel name, save to SQLite & eEPGCache."""
    epg_cfg = cfg.get("epg_pro_mizou1984", {}) if isinstance(cfg, dict) else {}
    if not epg_cfg.get("enabled", True):
        return {"ok": False, "matched_channels": 0, "events": 0, "error": "EPG disabled"}

    if not channels:
        channels = _load_cached_channels_for_epg()
    if not channels:
        st = {"ok": False, "matched_channels": 0, "events": 0, "error": "No cached channels", "updated_at": int(time.time())}
        _save_epg_status(st)
        return st

    # Build lookup from bouquet channels: tvg_id (lower) & normalized display name -> list of channel dicts
    by_id = {}
    by_name = {}
    for ch in channels:
        sref = (ch.get("stream_ref") or "").strip()
        eref = (ch.get("epg_ref") or "").strip()
        if not sref and not eref:
            continue
        tid = (ch.get("tvg_id") or "").strip().lower()
        if tid:
            by_id.setdefault(tid, []).append(ch)
        nk = _normalize_match_key(ch.get("name") or "")
        if nk:
            by_name.setdefault(nk, []).append(ch)

    if raw_xml_bytes is None:
        if not xmltv_url:
            st = {"ok": False, "matched_channels": 0, "events": 0, "error": "No XMLTV URL", "updated_at": int(time.time())}
            _save_epg_status(st)
            return st
        try:
            raw_xml_bytes = _fetch_xmltv_bytes(xmltv_url, timeout=25)
        except Exception as exc:
            st = {"ok": False, "matched_channels": 0, "events": 0, "error": str(exc), "updated_at": int(time.time())}
            _save_epg_status(st)
            if log_fn:
                log_fn("XMLTV fetch failed (%s): %s" % (xmltv_url, exc))
            return st

    if not raw_xml_bytes:
        st = {"ok": False, "matched_channels": 0, "events": 0, "error": "Empty XMLTV response", "updated_at": int(time.time())}
        _save_epg_status(st)
        return st

    now_ts = int(time.time())
    min_stop = now_ts - 3600       # keep events ending within last 1h
    max_start = now_ts + 48 * 3600 # next 48 hours keeps RAM fast on Enigma2 boxes
    tr_map = _load_translations_map(cfg)

    xmltv_id_to_refs = {}   # xmltv <channel id> -> dict(ref -> epg_id)
    events_by_ref = {}
    sqlite_rows = []
    matched_refs = set()
    tr_used = 0
    total_events = 0

    def _attach_channel_id(xml_id, ch_list):
        if not xml_id or not ch_list:
            return
        bucket = xmltv_id_to_refs.setdefault(xml_id, {})
        for ch in ch_list:
            eid = (ch.get("tvg_id") or "").strip() or normalize_epg_id(ch.get("name", "")) or xml_id
            for r in ((ch.get("stream_ref") or "").strip(), (ch.get("epg_ref") or "").strip()):
                if r:
                    bucket[r] = eid
                    matched_refs.add(r)

    try:
        stream = io.BytesIO(raw_xml_bytes)
        for _event, elem in ET.iterparse(stream, events=("end",)):
            tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
            if tag == "channel":
                xml_id = (elem.attrib.get("id") or "").strip()
                if xml_id:
                    # Direct tvg_id match
                    _attach_channel_id(xml_id, by_id.get(xml_id.lower()))
                    # Normalized display-name match (fixes channels without tvg-id!)
                    for dn in elem.findall("display-name"):
                        nk = _normalize_match_key(dn.text or "")
                        if nk and nk in by_name:
                            _attach_channel_id(xml_id, by_name[nk])
                elem.clear()
            elif tag == "programme":
                xml_id = (elem.attrib.get("channel") or "").strip()
                # Also match directly if programme channel matches bouquet tvg_id without <channel> header
                if xml_id and xml_id not in xmltv_id_to_refs and xml_id.lower() in by_id:
                    _attach_channel_id(xml_id, by_id.get(xml_id.lower()))
                ref_map = xmltv_id_to_refs.get(xml_id)
                if ref_map:
                    start_ts = _parse_xmltv_time(elem.attrib.get("start"))
                    stop_ts = _parse_xmltv_time(elem.attrib.get("stop"))
                    if start_ts and stop_ts > start_ts and stop_ts >= min_stop and start_ts <= max_start:
                        t_el = elem.find("title")
                        d_el = elem.find("desc")
                        title = (t_el.text or "").strip() if t_el is not None else ""
                        desc = (d_el.text or "").strip() if d_el is not None else ""
                        if title:
                            for ref, eid in ref_map.items():
                                tr_key = (eid.lower(), title.lower())
                                t_title = title
                                t_desc = desc
                                translated_only = ""
                                if tr_key in tr_map:
                                    t_title, maybe_desc = tr_map[tr_key]
                                    translated_only = t_title
                                    if maybe_desc:
                                        t_desc = maybe_desc
                                    tr_used += 1
                                events_by_ref.setdefault(ref, []).append({
                                    "start_ts": start_ts,
                                    "stop_ts": stop_ts,
                                    "title": t_title,
                                    "short_desc": t_desc[:240],
                                    "ext_desc": t_desc[:1000],
                                })
                                sqlite_rows.append((
                                    eid,
                                    ref,
                                    start_ts,
                                    stop_ts,
                                    title,
                                    desc[:400],
                                    translated_only,
                                    now_ts,
                                ))
                                total_events += 1
                elem.clear()
    except Exception as exc:
        st = {
            "ok": False,
            "matched_channels": len(matched_refs),
            "events": total_events,
            "error": "XML parse error: %s" % exc,
            "updated_at": now_ts,
        }
        _save_epg_status(st)
        if log_fn:
            log_fn("XMLTV parse warning: %s" % exc)
        return st

    # Persist matched events to shared SQLite DB (for EPG Pro + EPG Translator AI)
    if sqlite3 is not None and epg_cfg.get("shared_sqlite_enabled", True) and sqlite_rows:
        db_path = resolve_shared_sqlite_path(cfg)
        conn = None
        try:
            db_dir = os.path.dirname(db_path)
            if db_dir and not os.path.isdir(db_dir):
                os.makedirs(db_dir)
            conn = sqlite3.connect(db_path, timeout=10)
            _init_shared_db(conn)
            cur = conn.cursor()
            cur.execute("DELETE FROM epg_events WHERE stop_ts < ?", (now_ts - 3600,))
            cur.executemany(
                "INSERT OR REPLACE INTO epg_events "
                "(epg_id, service_ref, start_ts, stop_ts, title, short_desc, translated_title, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                sqlite_rows[:30000],
            )
            cur.execute(
                "INSERT OR REPLACE INTO meta (key, value, updated_at) VALUES (?, ?, ?)",
                ("last_epg_events_count", str(total_events), now_ts),
            )
            conn.commit()
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    pushed = _push_to_enigma2_epgcache(events_by_ref, log_fn=log_fn)
    status = {
        "ok": True,
        "matched_channels": len(matched_refs),
        "events": total_events,
        "pushed_to_cache": pushed,
        "translated_used": tr_used,
        "xmltv_url": xmltv_url,
        "updated_at": now_ts,
        "error": "",
    }
    _save_epg_status(status)
    if log_fn:
        log_fn("EPG sync done: %d refs matched, %d events, %d pushed to eEPGCache, %d translated" % (
            len(matched_refs), total_events, pushed, tr_used
        ))
    return status


def _trigger_translator_ai(cfg):
    tr_cfg = cfg.get("epg_translator_ai", {}) if isinstance(cfg, dict) else {}
    if not tr_cfg.get("enabled", True) or not tr_cfg.get("auto_trigger_after_update", True):
        return
    try:
        from Plugins.Extensions.EPGTranslatorAIMizou1984.plugin import start_translation_sync
        start_translation_sync(resolve_shared_sqlite_path(cfg))
        return
    except Exception:
        pass
    try:
        from Plugins.Extensions.EPGTranslatorAIMizou1984 import translator_engine
        if hasattr(translator_engine, "sync_from_shared_db"):
            translator_engine.sync_from_shared_db(resolve_shared_sqlite_path(cfg))
            return
    except Exception:
        pass

    configured_dir = (tr_cfg.get("plugin_path") or "").strip()
    dirs = [configured_dir] + KNOWN_TRANSLATOR_DIRS if configured_dir else KNOWN_TRANSLATOR_DIRS
    for pdir in dirs:
        if pdir and os.path.isdir(pdir):
            marker = os.path.join(pdir, ".translate_epg_pending")
            try:
                with open(marker, "w") as f:
                    f.write("translate\n")
                return
            except Exception:
                pass


def _run_epg_refresh_worker(cfg, channels=None, xmltv_url="", log_fn=None):
    # 1) Direct built-in XMLTV -> eEPGCache + Shared SQLite import (works even standalone!)
    epg_urls = _resolve_xmltv_urls(cfg, explicit_url=xmltv_url)
    ch_pool = channels if channels else _load_cached_channels_for_epg()
    if epg_urls and ch_pool:
        for u in epg_urls[:3]:
            res = sync_xmltv_to_epgcache(ch_pool, u, cfg, log_fn=log_fn)
            if res.get("events", 0) > 0:
                break

    # 2) Also notify EPG Pro Mizou1984 (direct call or marker file)
    triggered = False
    try:
        from Plugins.Extensions.EPGProMizou1984.plugin import start_epg_update
        start_epg_update()
        triggered = True
    except Exception:
        pass

    if not triggered:
        try:
            from Plugins.Extensions.EPGProMizou1984 import epg_engine
            if hasattr(epg_engine, "run_import"):
                epg_engine.run_import()
                triggered = True
        except Exception:
            pass

    if not triggered:
        for pdir in KNOWN_PLUGIN_DIRS:
            if pdir and os.path.isdir(pdir):
                marker = os.path.join(pdir, ".refresh_epg_pending")
                try:
                    with open(marker, "w") as f:
                        f.write("refresh\n")
                    break
                except Exception:
                    pass

    # 3) Notify EPG Translator AI mizou1984
    _trigger_translator_ai(cfg)


def trigger_epg_pro_refresh(cfg, background=True, channels=None, xmltv_url="", log_fn=None):
    """Import XMLTV into Enigma2 eEPGCache & notify EPG Pro + Translator AI without blocking GUI."""
    epg_on = cfg.get("epg_pro_mizou1984", {}).get("auto_trigger_after_update", True)
    tr_on = cfg.get("epg_translator_ai", {}).get("auto_trigger_after_update", True)
    if not epg_on and not tr_on:
        return False

    if background:
        import threading
        t = threading.Thread(target=_run_epg_refresh_worker, args=(cfg, channels, xmltv_url, log_fn))
        t.daemon = True
        t.start()
        return True

    _run_epg_refresh_worker(cfg, channels=channels, xmltv_url=xmltv_url, log_fn=log_fn)
    return True
