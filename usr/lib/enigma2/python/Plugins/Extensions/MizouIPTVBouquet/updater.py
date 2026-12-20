# -*- coding: utf-8 -*-
"""
Safe Auto-Updater for Mizou IPTV Bouquet (GitHub Raw HTTPS).
Preserves /etc/enigma2/mizou_iptv_config.json and user bouquets.
Python 2/3 compatible.
"""
from __future__ import print_function
import os
import re
import ssl

try:
    from urllib.request import Request, urlopen
except ImportError:
    from urllib2 import Request, urlopen

from .converter import load_config

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_VERSION = "2.0.1"
DEFAULT_OWNER = "mizouh1984"
DEFAULT_REPO = "MizouIPTVBouquet"
DEFAULT_BRANCH = "main"
PLUGIN_REL_BASE = "usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet"
UPDATE_FILES = (
    "__init__.py",
    "plugin.py",
    "converter.py",
    "epg_bridge.py",
    "picon_downloader.py",
    "web_server.py",
    "updater.py",
    "plugin.png",
    "plugin_fhd.png",
)


def _safe_part(val, fallback):
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "", (val or "").strip())[:64]
    return cleaned or fallback


def get_current_version():
    init_path = os.path.join(PLUGIN_DIR, "__init__.py")
    try:
        with open(init_path, "r") as f:
            text = f.read()
        m = re.search(r'__version__\s*=\s*["\']([0-9A-Za-z._-]+)["\']', text)
        if m:
            return m.group(1)
    except Exception:
        pass
    return DEFAULT_VERSION


def parse_version(v):
    nums = [int(x) for x in re.findall(r"\d+", str(v or "0"))[:4]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _raw_base(cfg=None):
    if cfg is None:
        cfg = load_config()
    upd = cfg.get("auto_update", {}) if isinstance(cfg, dict) else {}
    owner = _safe_part(upd.get("owner"), DEFAULT_OWNER)
    repo = _safe_part(upd.get("repo"), DEFAULT_REPO)
    branch = _safe_part(upd.get("branch"), DEFAULT_BRANCH)
    return "https://raw.githubusercontent.com/%s/%s/%s" % (owner, repo, branch)


def _fetch_bytes(url, timeout=15):
    req = Request(url, headers={"User-Agent": "MizouIPTVBouquet-Updater/" + get_current_version()})
    try:
        resp = urlopen(req, timeout=timeout)
    except Exception as exc:
        msg = str(exc).lower()
        if "ssl" in msg or "certificate" in msg or "verify" in msg:
            ctx = ssl._create_unverified_context()
            resp = urlopen(req, timeout=timeout, context=ctx)
        else:
            raise
    return resp.read(2 * 1024 * 1024)


def check_for_update(cfg=None):
    current = get_current_version()
    base = _raw_base(cfg)
    raw = _fetch_bytes(base + "/version.txt", timeout=12)
    latest = raw.decode("utf-8", errors="ignore").strip().splitlines()[0].strip()
    if not re.match(r"^[0-9]+\.[0-9]+", latest):
        raise ValueError("Invalid version.txt received from GitHub.")
    return {
        "current": current,
        "latest": latest,
        "has_update": parse_version(latest) > parse_version(current),
        "raw_base": base,
    }


def apply_update(cfg=None):
    info = check_for_update(cfg)
    base = info["raw_base"]
    updated = []
    for fname in UPDATE_FILES:
        url = "%s/%s/%s" % (base, PLUGIN_REL_BASE, fname)
        try:
            data = _fetch_bytes(url, timeout=20)
        except Exception:
            if fname.endswith(".png"):
                continue
            raise
        if not data or len(data) < 16:
            if fname.endswith(".png"):
                continue
            raise ValueError("Downloaded file is empty: %s" % fname)
        if fname.endswith(".py"):
            head = data[:120].decode("utf-8", errors="ignore").lstrip().lower()
            if head.startswith("<!doctype") or head.startswith("<html"):
                raise ValueError("Unexpected HTML response while updating %s" % fname)
        dest = os.path.join(PLUGIN_DIR, fname)
        tmp = dest + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.rename(tmp, dest)
        updated.append(fname)
    return {
        "current": info["current"],
        "latest": info["latest"],
        "updated_files": len(updated),
        "has_update": info["has_update"],
    }
