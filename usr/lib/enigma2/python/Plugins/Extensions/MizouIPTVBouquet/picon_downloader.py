# -*- coding: utf-8 -*-
"""
Fast Non-Blocking Picon (Channel Logo) Downloader for Enigma2.
Uses short timeouts, a global time budget, and a dead-host circuit breaker
so slow logo servers never freeze the channel list.
"""
from __future__ import print_function
import os
import re
import threading
import time

try:
    from urllib.request import Request, urlopen
    from urllib.parse import urlparse
except ImportError:
    from urllib2 import Request, urlopen
    from urlparse import urlparse

UA = "Mozilla/5.0 (Enigma2; MizouIPTVBouquet/2.0.5)"


def normalize_snp(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def get_picon_filename(ch, naming="service_ref"):
    if naming == "snp":
        slug = normalize_snp(ch.get("name", ""))
        return "%s.png" % (slug or "channel")
    ref = (ch.get("stream_ref") or "").rstrip(":")
    return "%s.png" % ref.replace(":", "_")


def _host_of(url):
    try:
        return (urlparse(url).netloc or "").lower()
    except Exception:
        return ""


def _download_file(url, dest_path, timeout=3):
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        return False
    try:
        req = Request(url, headers={"User-Agent": UA})
        resp = urlopen(req, timeout=timeout)
        data = resp.read(2 * 1024 * 1024)  # 2MB safety cap per logo
        if data and len(data) > 64:
            tmp = dest_path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.rename(tmp, dest_path)
            return True
    except Exception:
        pass
    return False


def download_picons(channels, picon_cfg, max_seconds=20):
    if not picon_cfg.get("enabled", True):
        return (0, 0)

    target_dir = picon_cfg.get("target_path", "/usr/share/enigma2/picon")
    naming = picon_cfg.get("naming", "service_ref")
    overwrite = picon_cfg.get("overwrite_existing", False)
    # Clamp timeout to 3s max so dead logos cannot block Enigma2
    timeout = min(max(int(picon_cfg.get("timeout_seconds", 3) or 3), 1), 3)
    fallback_repo = (picon_cfg.get("fallback_repo_url") or "").rstrip("/")

    if not os.path.isdir(target_dir):
        try:
            os.makedirs(target_dir)
        except Exception:
            return (0, len(channels))

    ok_count = 0
    skip_or_fail = 0
    started = time.time()
    host_failures = {}

    for ch in channels:
        if max_seconds and (time.time() - started) > max_seconds:
            break
        fname = get_picon_filename(ch, naming)
        dest = os.path.join(target_dir, fname)
        if os.path.isfile(dest) and not overwrite:
            ok_count += 1
            continue

        logo_url = ch.get("logo") or ""
        downloaded = False
        if logo_url:
            host = _host_of(logo_url)
            if host_failures.get(host, 0) < 2:
                downloaded = _download_file(logo_url, dest, timeout=timeout)
                if not downloaded and host:
                    host_failures[host] = host_failures.get(host, 0) + 1

        if not downloaded and fallback_repo:
            fb_host = _host_of(fallback_repo)
            if host_failures.get(fb_host, 0) < 2:
                downloaded = _download_file("%s/%s" % (fallback_repo, fname), dest, timeout=timeout)
                if not downloaded and fb_host:
                    host_failures[fb_host] = host_failures.get(fb_host, 0) + 1

        if downloaded:
            ok_count += 1
        else:
            skip_or_fail += 1

    return (ok_count, skip_or_fail)


def download_picons_async(channels, picon_cfg, max_seconds=30):
    t = threading.Thread(target=download_picons, args=(list(channels), dict(picon_cfg), max_seconds))
    t.daemon = True
    t.start()
    return t
