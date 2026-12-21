# -*- coding: utf-8 -*-
"""
EPG Pro Mizou1984 Bridge Module
Links generated IPTV bouquets with EPG Pro Mizou1984 sources/channels XML
and triggers automatic EPG refresh after every bouquet update.
"""
from __future__ import print_function
import os
import re
import xml.sax.saxutils as saxutils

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


def normalize_epg_id(name):
    cleaned = re.sub(r"\b(4k|uhd|fhd|hd|sd|hevc|h265|h264|raw|50fps|60fps|vip|backup)\b", "", name or "", flags=re.I)
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "", cleaned).lower()
    return "%s.mizou" % cleaned if cleaned else ""


def write_epg_mappings(channels, slug, bouquet_name, xmltv_url, cfg):
    epg_cfg = cfg.get("epg_pro_mizou1984", {})
    if not epg_cfg.get("enabled", True):
        return []

    target_dirs = detect_epg_dirs()
    written = []
    source_name = epg_cfg.get("source_name") or (bouquet_name + " (Mizou1984)")
    ref_mode = epg_cfg.get("ref_mode", "1_0_1")
    fallback_norm = epg_cfg.get("fallback_to_normalized_name", True)

    xml_channels = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<!-- Auto-generated for EPG Pro Mizou1984 -->',
        '<channels>',
    ]
    for ch in channels:
        epg_id = (ch.get("tvg_id") or "").strip()
        if not epg_id and fallback_norm:
            epg_id = normalize_epg_id(ch.get("name", ""))
        if not epg_id:
            continue
        ref = ch.get("epg_ref") if ref_mode == "1_0_1" else ch.get("stream_ref")
        name = ch.get("name", "")
        xml_channels.append(
            '  <channel id=%s>%s</channel> <!-- %s -->' % (
                saxutils.quoteattr(epg_id),
                saxutils.escape(ref or ""),
                saxutils.escape(name).replace("--", "-"),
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
        with open(ch_path, "w") as f:
            f.write(channels_content)
        with open(src_path, "w") as f:
            f.write(sources_content)
        written.extend([ch_path, src_path])
    return written


def _run_epg_refresh_worker(cfg):
    try:
        from Plugins.Extensions.EPGProMizou1984.plugin import start_epg_update
        start_epg_update()
        return
    except Exception:
        pass

    try:
        from Plugins.Extensions.EPGProMizou1984 import epg_engine
        if hasattr(epg_engine, "run_import"):
            epg_engine.run_import()
            return
    except Exception:
        pass

    # Fallback marker file watched by EPG Pro Mizou1984 / EPGImport
    for pdir in KNOWN_PLUGIN_DIRS:
        if os.path.isdir(pdir):
            marker = os.path.join(pdir, ".refresh_epg_pending")
            try:
                with open(marker, "w") as f:
                    f.write("refresh\n")
                return
            except Exception:
                pass


def trigger_epg_pro_refresh(cfg, background=True):
    """Notify EPG Pro Mizou1984 without ever blocking the Enigma2 GUI or channel list."""
    if not cfg.get("epg_pro_mizou1984", {}).get("auto_trigger_after_update", True):
        return False

    if background:
        import threading
        t = threading.Thread(target=_run_epg_refresh_worker, args=(cfg,))
        t.daemon = True
        t.start()
        return True

    _run_epg_refresh_worker(cfg)
    return True
