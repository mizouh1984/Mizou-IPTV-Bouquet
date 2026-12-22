# -*- coding: utf-8 -*-
"""
Safe Auto-Updater for Mizou IPTV Bouquet (GitHub Raw HTTPS).
Preserves /etc/enigma2/mizou_iptv_config.json and user bouquets.
Includes legacy repo migration, canonical fallback, CDN cache-busting,
curl/wget fallback, Python syntax check before overwrite, and stale bytecode cleanup.
Python 2/3 compatible.
"""
from __future__ import print_function
import os
import re
import ssl
import subprocess
import time

try:
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
except ImportError:
    from urllib2 import Request, urlopen, HTTPError

from .converter import load_config, save_config

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
CANONICAL_OWNER = "mizouh1984"
CANONICAL_REPO = "Mizou-IPTV-Bouquet"
CANONICAL_BRANCH = "main"
DEFAULT_VERSION = "2.1.2"
DEFAULT_OWNER = "mizouh1984"
DEFAULT_REPO = "Mizou-IPTV-Bouquet"
DEFAULT_BRANCH = "main"
PLUGIN_REL_BASE = "usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet"
LOG_PATH = "/tmp/mizou_iptv.log"
UPDATE_FILES = (
    "__init__.py",
    "plugin.py",
    "converter.py",
    "epg_bridge.py",
    "picon_downloader.py",
    "smart_tools.py",
    "web_server.py",
    "updater.py",
    "plugin.png",
    "plugin_fhd.png",
)


def _log(msg):
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_PATH, "ab") as f:
            line = "[%s] [updater] %s\n" % (ts, msg)
            f.write(line.encode("utf-8", errors="ignore") if hasattr(line, "encode") else line)
    except Exception:
        pass


def _safe_part(val, fallback):
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]", "", (val or "").strip())[:64]
    return cleaned or fallback


def _normalize_repo(owner, repo, branch):
    ow = _safe_part(owner, CANONICAL_OWNER)
    rp = _safe_part(repo, CANONICAL_REPO)
    br = _safe_part(branch, CANONICAL_BRANCH)
    if ow.lower() == "mizou1984":
        ow = CANONICAL_OWNER
    if rp.lower() in ("mizou-iptv-bouquet", "mizouiptvbouquet"):
        rp = CANONICAL_REPO
    return ow, rp, br


def _cache_bust(url):
    sep = "&" if "?" in url else "?"
    return "%s%st=%d" % (url, sep, int(time.time()))


def get_current_version():
    init_path = os.path.join(PLUGIN_DIR, "__init__.py")
    try:
        with open(init_path, "rb") as f:
            text = f.read().decode("utf-8", errors="ignore")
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
    owner, repo, branch = _normalize_repo(
        upd.get("owner"), upd.get("repo"), upd.get("branch")
    )
    return "https://raw.githubusercontent.com/%s/%s/%s" % (owner, repo, branch)


def _default_raw_base():
    return "https://raw.githubusercontent.com/%s/%s/%s" % (
        CANONICAL_OWNER, CANONICAL_REPO, CANONICAL_BRANCH
    )


def _fetch_via_cli(url, timeout=18):
    t = str(int(timeout))
    ua = "MizouIPTVBouquet-Updater/" + get_current_version()
    candidates = [
        ["curl", "-sSLk", "--fail", "--max-time", t, "-H", "Cache-Control: no-cache", "-A", ua, url],
        ["wget", "-q", "--no-check-certificate", "-T", t, "--header=Cache-Control: no-cache", "-U", ua, "-O", "-", url],
    ]
    for cmd in candidates:
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            out, err = proc.communicate()
            if proc.returncode == 0 and out:
                return out[:2 * 1024 * 1024]
            if err:
                _log("%s failed (%s): %s" % (cmd[0], proc.returncode, err[:160]))
        except OSError:
            continue
        except Exception as exc:
            _log("%s error: %s" % (cmd[0], exc))
    return None


def _fetch_bytes(url, timeout=15):
    full_url = _cache_bust(url)
    ua = "MizouIPTVBouquet-Updater/" + get_current_version()
    req = Request(full_url, headers={
        "User-Agent": ua,
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    })
    last_exc = None
    try:
        try:
            resp = urlopen(req, timeout=timeout)
        except HTTPError:
            raise
        except Exception as exc:
            msg = str(exc).lower()
            if "ssl" in msg or "certificate" in msg or "verify" in msg or "tls" in msg or "handshake" in msg:
                ctx = ssl._create_unverified_context()
                resp = urlopen(req, timeout=timeout, context=ctx)
            else:
                raise
        data = resp.read(2 * 1024 * 1024)
        if data:
            return data
    except HTTPError as exc:
        last_exc = exc
        if exc.code == 404:
            raise
        _log("urllib HTTP %s for %s" % (exc.code, url))
    except Exception as exc:
        last_exc = exc
        _log("urllib error for %s: %s" % (url, exc))

    cli_data = _fetch_via_cli(full_url, timeout=timeout)
    if cli_data:
        _log("CLI fallback succeeded for %s (%d bytes)" % (url, len(cli_data)))
        return cli_data
    if last_exc is not None:
        raise last_exc
    raise IOError("Empty response from %s" % url)


def _extract_version(raw):
    text = raw.decode("utf-8", errors="ignore").lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Empty version.txt received from GitHub.")
    latest = text.splitlines()[0].strip()
    if not re.match(r"^[0-9]+\.[0-9]+", latest):
        raise ValueError("Invalid version.txt received from GitHub: %s" % latest[:40])
    return latest


def check_for_update(cfg=None):
    current = get_current_version()
    if cfg is None:
        cfg = load_config()
    base = _raw_base(cfg)
    used_default = False
    try:
        raw = _fetch_bytes(base + "/version.txt", timeout=12)
    except Exception as first_exc:
        fallback_base = _default_raw_base()
        if base != fallback_base:
            _log("Primary repo %s/version.txt failed (%s); trying canonical %s/version.txt" % (base, first_exc, fallback_base))
            try:
                raw = _fetch_bytes(fallback_base + "/version.txt", timeout=12)
                base = fallback_base
                used_default = True
            except Exception as second_exc:
                _log("Canonical repo %s/version.txt failed: %s" % (fallback_base, second_exc))
                raise IOError("%s (%s)" % (second_exc, fallback_base))
        else:
            _log("Version check failed at %s/version.txt: %s" % (base, first_exc))
            raise IOError("%s (%s)" % (first_exc, base))
    if used_default and isinstance(cfg, dict):
        try:
            cfg.setdefault("auto_update", {})
            cfg["auto_update"]["owner"] = CANONICAL_OWNER
            cfg["auto_update"]["repo"] = CANONICAL_REPO
            cfg["auto_update"]["branch"] = CANONICAL_BRANCH
            save_config(cfg)
        except Exception:
            pass
    latest = _extract_version(raw)
    _log("Checked update: current=%s latest=%s base=%s" % (current, latest, base))
    return {
        "current": current,
        "latest": latest,
        "has_update": parse_version(latest) > parse_version(current),
        "raw_base": base,
    }


def _clean_bytecode(py_path):
    stem = py_path[:-3] if py_path.endswith(".py") else py_path
    for ext in (".pyc", ".pyo"):
        try:
            p = stem + ext
            if os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass
    cache_dir = os.path.join(PLUGIN_DIR, "__pycache__")
    mod_name = os.path.basename(stem)
    if os.path.isdir(cache_dir):
        try:
            for entry in os.listdir(cache_dir):
                if entry.startswith(mod_name + ".") and (entry.endswith(".pyc") or entry.endswith(".pyo")):
                    os.remove(os.path.join(cache_dir, entry))
        except Exception:
            pass


def _resolve_file_url(base, rel_prefix, fname):
    if rel_prefix:
        return "%s/%s/%s" % (base, rel_prefix.strip("/"), fname)
    return "%s/%s" % (base, fname)


def _commit_staged_file(tmp, dest):
    try:
        os.rename(tmp, dest)
        return
    except OSError:
        # Fallback if os.rename fails on older filesystems
        with open(tmp, "rb") as rf:
            data = rf.read()
        with open(dest, "wb") as wf:
            wf.write(data)
        try:
            os.remove(tmp)
        except Exception:
            pass


def apply_update(cfg=None):
    info = check_for_update(cfg)
    base = info["raw_base"]
    rel_candidates = [PLUGIN_REL_BASE, "MizouIPTVBouquet", ""]
    chosen_prefix = PLUGIN_REL_BASE
    # Probe __init__.py across layouts so online update works even if files are at repo root
    first_init_data = None
    last_probe_exc = None
    for prefix in rel_candidates:
        probe_url = _resolve_file_url(base, prefix, "__init__.py")
        try:
            data = _fetch_bytes(probe_url, timeout=18)
            if data and len(data) >= 16:
                head = data[:120].decode("utf-8", errors="ignore").lstrip().lower()
                if not head.startswith("<!doctype") and not head.startswith("<html"):
                    chosen_prefix = prefix
                    first_init_data = data
                    break
        except Exception as exc:
            last_probe_exc = exc
            _log("Probe failed for %s: %s" % (probe_url, exc))
    if first_init_data is None:
        raise IOError("Could not locate plugin files at %s (%s)" % (base, last_probe_exc))

    staged = []
    try:
        for fname in UPDATE_FILES:
            if fname == "__init__.py" and first_init_data is not None:
                data = first_init_data
            else:
                url = _resolve_file_url(base, chosen_prefix, fname)
                try:
                    data = _fetch_bytes(url, timeout=22)
                except Exception as exc:
                    if fname.endswith(".png"):
                        _log("Skipping optional icon %s: %s" % (fname, exc))
                        continue
                    raise
            if not data or len(data) < 16:
                if fname.endswith(".png"):
                    continue
                raise ValueError("Downloaded file is empty: %s" % fname)
            if fname.endswith(".py"):
                # Strip UTF-8 BOM if present so compile() never fails on edited files
                if data.startswith(b"\xef\xbb\xbf"):
                    data = data[3:]
                head = data[:120].decode("utf-8", errors="ignore").lstrip().lower()
                if head.startswith("<!doctype") or head.startswith("<html"):
                    raise ValueError("Unexpected HTML response while updating %s" % fname)
                compile(data, fname, "exec")
            dest = os.path.join(PLUGIN_DIR, fname)
            tmp = dest + ".upd_tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            try:
                os.chmod(tmp, 0o644)
            except Exception:
                pass
            staged.append((fname, tmp, dest))

        # Commit all staged files only after every .py downloaded and compiled cleanly
        updated = []
        for fname, tmp, dest in staged:
            _commit_staged_file(tmp, dest)
            if fname.endswith(".py"):
                _clean_bytecode(dest)
            updated.append(fname)
        _log("Applied update v%s -> v%s (%d files, prefix='%s')" % (info["current"], info["latest"], len(updated), chosen_prefix))
        return {
            "current": info["current"],
            "latest": info["latest"],
            "updated_files": len(updated),
            "has_update": info["has_update"],
        }
    except Exception:
        for _fname, tmp, _dest in staged:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except Exception:
                pass
        raise
