# -*- coding: utf-8 -*-
"""
Mizou IPTV Bouquet Plugin for Enigma2 (v2.1.2)
- Auto-detected Full HD (1920x1080) & HD (1280x720) skins
- Redesigned card-style Server/Bouquet list with status bar, mode badge & host subtitle
- Automatic update notification popup when opening the plugin
- Green button: Add Server / Playlist (stacked Host -> Username -> Password)
- Yellow / OK: Load Channels | 0: Edit | Blue: PC Web Entry | MENU: Settings | INFO: Update
"""
from __future__ import print_function
import os
import threading
import time
import traceback

from Plugins.Plugin import PluginDescriptor
from Screens.Screen import Screen
from Screens.MessageBox import MessageBox
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from Components.Pixmap import Pixmap
from Components.ConfigList import ConfigListScreen
from Components.Sources.StaticText import StaticText
from Components.config import (
    ConfigText,
    ConfigPassword,
    ConfigSelection,
    ConfigYesNo,
    ConfigInteger,
    getConfigListEntry,
)
from enigma import eTimer

try:
    from urllib.parse import urlparse
except ImportError:
    from urlparse import urlparse

try:
    from enigma import getDesktop
except ImportError:
    getDesktop = None

try:
    from enigma import eListboxPythonMultiContent, gFont, RT_HALIGN_LEFT, RT_HALIGN_RIGHT, RT_HALIGN_CENTER, RT_VALIGN_CENTER
    from Components.MultiContent import MultiContentEntryText
    _HAS_MULTICONTENT = True
except ImportError:
    _HAS_MULTICONTENT = False

try:
    from Screens.Standby import TryQuitMainloop
except ImportError:
    TryQuitMainloop = None

from .converter import (
    load_config,
    save_config,
    get_sources,
    upsert_source,
    delete_source,
    run_update,
    reload_enigma2_bouquets,
    sync_cron_job,
    _slugify,
)
from .web_server import start_web_server, get_web_server_url
from .updater import check_for_update, apply_update, get_current_version

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
_AUTO_TIMER = None
_UPDATE_STATE = {"prompted_version": None}


def _is_fhd():
    try:
        if getDesktop is not None:
            return getDesktop(0).size().width() >= 1920
    except Exception:
        pass
    return True


def _load_logo(widget, fhd=True):
    try:
        names = ("plugin_fhd.png", "plugin.png") if fhd else ("plugin.png", "plugin_fhd.png")
        for n in names:
            p = os.path.join(PLUGIN_DIR, n)
            if os.path.isfile(p) and widget is not None:
                if widget.instance is not None:
                    widget.instance.setPixmapFromFile(p)
                return
    except Exception:
        pass


def _format_host(src):
    if not isinstance(src, dict):
        return ""
    raw = str(src.get("server") or src.get("m3u_url") or "").strip()
    if not raw:
        return "No server URL configured"
    try:
        parsed = urlparse(raw)
        if parsed.scheme and parsed.netloc:
            host = "%s://%s" % (parsed.scheme, parsed.netloc)
            if src.get("mode") != "xtream" and parsed.path and parsed.path != "/":
                path = parsed.path[:30]
                if len(parsed.path) > 30:
                    path += "..."
                return host + path
            return host
    except Exception:
        pass
    return raw.split("?")[0][:46]


def _fmt_num(val):
    try:
        return "{:,}".format(int(val or 0))
    except Exception:
        return str(val or 0)


def _log_crash(label):
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open("/tmp/mizou_iptv.log", "ab") as f:
            msg = "[%s] [ui-error] %s\n%s\n" % (ts, label, traceback.format_exc())
            f.write(msg.encode("utf-8", errors="ignore") if hasattr(msg, "encode") else msg)
    except Exception:
        pass


def _safe_str(val, fallback=""):
    if val is None:
        return fallback
    try:
        if isinstance(val, bytes):
            return val.decode("utf-8", errors="ignore")
        return str(val)
    except Exception:
        try:
            return val.encode("utf-8", errors="ignore")
        except Exception:
            return fallback


def _safe_choice(val, choices, fallback):
    valid = [c[0] for c in choices]
    s = _safe_str(val, fallback).strip()
    return s if s in valid else fallback


def _safe_int(val, fallback, lo=1024, hi=65535):
    try:
        n = int(str(val).strip())
        if lo <= n <= hi:
            return n
    except Exception:
        pass
    return fallback


def _safe_section(cfg, key):
    if isinstance(cfg, dict) and isinstance(cfg.get(key), dict):
        return cfg[key]
    return {}


class _MainThreadJobRunner(object):
    """Runs blocking network jobs in a daemon thread while polling via a MAIN-THREAD eTimer.
    Avoids creating eTimer inside worker threads (which silently fails on OpenATV/OpenPLi!)."""
    def __init__(self):
        self._timer = eTimer()
        self._pending = None
        self._on_done = None
        self._on_error = None
        self._busy = False
        try:
            self._timer.callback.append(self._poll)
        except AttributeError:
            self._timer.timeout.get().append(self._poll)

    def start(self, worker, on_done=None, on_error=None):
        if self._busy:
            return False
        self._busy = True
        self._pending = None
        self._on_done = on_done
        self._on_error = on_error

        def _target():
            try:
                res = worker()
                self._pending = ("ok", res)
            except Exception as exc:
                self._pending = ("err", exc)

        th = threading.Thread(target=_target)
        th.daemon = True
        th.start()
        self._timer.start(250, False)
        return True

    def stop(self):
        try:
            self._timer.stop()
        except Exception:
            pass

    def _poll(self):
        if self._pending is None:
            return
        status, payload = self._pending
        self._pending = None
        self._busy = False
        self.stop()
        try:
            if status == "ok" and self._on_done:
                self._on_done(payload)
            elif status == "err" and self._on_error:
                self._on_error(payload)
        except Exception:
            _log_crash("JobRunner callback")


def _build_server_entry(src, fhd=True, alt=False):
    if not _HAS_MULTICONTENT:
        if src is None:
            return ("No servers yet — Press Green (Add Server) or Blue (PC Web Entry)", None)
        mode_tag = "XTREAM" if src.get("mode") == "xtream" else "M3U"
        cnt = int(src.get("channel_count") or 0)
        upd = src.get("last_updated") or "Not updated"
        return ("%s  [%s | %s CH | %s]" % (src.get("name") or src.get("id"), mode_tag, _fmt_num(cnt), upd), src)

    if fhd:
        row_w, row_h = 1648, 96
        bar_w = 8
        name_x, name_w, name_y, name_h = 28, 760, 12, 40
        host_x, host_w, host_y, host_h = 28, 760, 54, 30
        badge_x, badge_w, badge_y, badge_h = 820, 150, 26, 44
        ch_x, ch_w, ch_y, ch_h = 1010, 220, 18, 60
        upd_x, upd_w, upd_y, upd_h = 1260, 360, 18, 60
    else:
        row_w, row_h = 1084, 72
        bar_w = 6
        name_x, name_w, name_y, name_h = 20, 490, 8, 30
        host_x, host_w, host_y, host_h = 20, 490, 40, 24
        badge_x, badge_w, badge_y, badge_h = 528, 112, 18, 36
        ch_x, ch_w, ch_y, ch_h = 660, 150, 12, 48
        upd_x, upd_w, upd_y, upd_h = 826, 238, 12, 48

    bg_norm = 0x101925 if alt else 0x0d1520
    bg_sel = 0x132b43

    if src is None:
        return [
            None,
            MultiContentEntryText(
                pos=(0, 0), size=(row_w, row_h), font=0,
                flags=RT_HALIGN_CENTER | RT_VALIGN_CENTER,
                text="No servers yet — Press Green (Add Server) or Blue (PC Web Entry)",
                color=0x94a3b8, color_sel=0xe2e8f0,
                backcolor=bg_norm, backcolor_sel=bg_sel,
            ),
        ]

    is_xt = src.get("mode") == "xtream"
    mode_lbl = "XTREAM" if is_xt else "M3U"
    cnt = int(src.get("channel_count") or 0)
    upd = str(src.get("last_updated") or "Not updated")
    name = str(src.get("name") or src.get("id") or "Bouquet")
    host = _format_host(src)
    has_ch = cnt > 0

    bar_color = 0x22c55e if has_ch else 0xf59e0b
    badge_bg = 0x0c4a6e if is_xt else 0x115e59
    badge_fg = 0x7dd3fc if is_xt else 0x5eead4
    ch_fg = 0x4ade80 if has_ch else 0xfbbf24

    return [
        src,
        # Base card background
        MultiContentEntryText(
            pos=(0, 0), size=(row_w, row_h), font=1,
            flags=RT_HALIGN_LEFT | RT_VALIGN_CENTER, text="",
            color=bg_norm, color_sel=bg_sel,
            backcolor=bg_norm, backcolor_sel=bg_sel,
        ),
        # Left status accent bar (green = channels loaded, amber = 0 ch)
        MultiContentEntryText(
            pos=(0, 4), size=(bar_w, row_h - 8), font=1,
            flags=RT_HALIGN_LEFT | RT_VALIGN_CENTER, text="",
            color=bar_color, color_sel=bar_color,
            backcolor=bar_color, backcolor_sel=bar_color,
        ),
        # Server / Bouquet name
        MultiContentEntryText(
            pos=(name_x, name_y), size=(name_w, name_h), font=0,
            flags=RT_HALIGN_LEFT | RT_VALIGN_CENTER, text=name,
            color=0xf8fafc, color_sel=0xffffff,
            backcolor=bg_norm, backcolor_sel=bg_sel,
        ),
        # Safe host subtitle
        MultiContentEntryText(
            pos=(host_x, host_y), size=(host_w, host_h), font=1,
            flags=RT_HALIGN_LEFT | RT_VALIGN_CENTER, text=host,
            color=0x7d91a6, color_sel=0xbae6fd,
            backcolor=bg_norm, backcolor_sel=bg_sel,
        ),
        # Mode badge (XTREAM / M3U)
        MultiContentEntryText(
            pos=(badge_x, badge_y), size=(badge_w, badge_h), font=2,
            flags=RT_HALIGN_CENTER | RT_VALIGN_CENTER, text=mode_lbl,
            color=badge_fg, color_sel=0xffffff,
            backcolor=badge_bg, backcolor_sel=0x0284c7,
        ),
        # Channel count
        MultiContentEntryText(
            pos=(ch_x, ch_y), size=(ch_w, ch_h), font=0,
            flags=RT_HALIGN_CENTER | RT_VALIGN_CENTER,
            text="%s CH" % _fmt_num(cnt),
            color=ch_fg, color_sel=ch_fg,
            backcolor=bg_norm, backcolor_sel=bg_sel,
        ),
        # Last updated timestamp
        MultiContentEntryText(
            pos=(upd_x, upd_y), size=(upd_w, upd_h), font=1,
            flags=RT_HALIGN_RIGHT | RT_VALIGN_CENTER, text=upd,
            color=0x94a3b8, color_sel=0xe2e8f0,
            backcolor=bg_norm, backcolor_sel=bg_sel,
        ),
    ]


class _ServerCardList(MenuList):
    def __init__(self, items, fhd=True):
        if _HAS_MULTICONTENT:
            MenuList.__init__(self, items, enableWrapAround=True, content=eListboxPythonMultiContent)
            if fhd:
                self.l.setFont(0, gFont("Regular", 28))
                self.l.setFont(1, gFont("Regular", 21))
                self.l.setFont(2, gFont("Regular", 19))
                self.l.setItemHeight(96)
            else:
                self.l.setFont(0, gFont("Regular", 20))
                self.l.setFont(1, gFont("Regular", 15))
                self.l.setFont(2, gFont("Regular", 14))
                self.l.setItemHeight(72)
        else:
            MenuList.__init__(self, items)

    def getSelectedSource(self):
        cur = self.getCurrent()
        if _HAS_MULTICONTENT:
            return cur[0] if isinstance(cur, (list, tuple)) and cur else None
        return cur[1] if isinstance(cur, (list, tuple)) and len(cur) > 1 else None


class MizouIPTVAddScreen(ConfigListScreen, Screen):
    _SKIN_FHD = """
    <screen name="MizouIPTVAddScreen" position="center,center" size="1560,768" title="Add Server / Playlist - Mizou IPTV Bouquet" flags="wfNoBorder" backgroundColor="#0b1117">
      <eLabel position="0,0" size="1560,116" backgroundColor="#101925" zPosition="-1" />
      <eLabel position="0,116" size="1560,2" backgroundColor="#1e3a5f" zPosition="1" />
      <widget name="logo" position="32,18" size="200,80" alphatest="blend" />
      <widget name="title" position="252,22" size="1260,40" font="Regular;32" foregroundColor="#f8fafc" transparent="1" />
      <widget name="subtitle" position="252,66" size="1260,32" font="Regular;22" foregroundColor="#38bdf8" transparent="1" />
      <widget name="config" position="44,144" size="1472,460" itemHeight="58" scrollbarMode="showOnDemand" backgroundColor="#0d1520" />
      <eLabel position="44,624" size="1472,1" backgroundColor="#1f2e40" />
      <widget name="hint" position="44,636" size="1472,38" font="Regular;22" foregroundColor="#94a3b8" transparent="1" />
      <widget source="key_red" render="Label" position="44,688" size="300,58" font="Regular;24" halign="center" valign="center" backgroundColor="#991b1b" foregroundColor="#ffffff" />
      <widget source="key_green" render="Label" position="374,688" size="600,58" font="Regular;24" halign="center" valign="center" backgroundColor="#166534" foregroundColor="#ffffff" />
      <widget source="key_yellow" render="Label" position="1004,688" size="512,58" font="Regular;24" halign="center" valign="center" backgroundColor="#a16207" foregroundColor="#ffffff" />
    </screen>
    """
    _SKIN_HD = """
    <screen name="MizouIPTVAddScreen" position="center,center" size="1040,560" title="Add Server / Playlist - Mizou IPTV Bouquet" flags="wfNoBorder" backgroundColor="#0b1117">
      <eLabel position="0,0" size="1040,76" backgroundColor="#101925" zPosition="-1" />
      <eLabel position="0,76" size="1040,2" backgroundColor="#1e3a5f" zPosition="1" />
      <widget name="logo" position="20,18" size="100,40" alphatest="blend" />
      <widget name="title" position="138,12" size="868,30" font="Regular;24" foregroundColor="#f8fafc" transparent="1" />
      <widget name="subtitle" position="138,44" size="868,24" font="Regular;17" foregroundColor="#38bdf8" transparent="1" />
      <widget name="config" position="28,94" size="984,344" itemHeight="44" scrollbarMode="showOnDemand" backgroundColor="#0d1520" />
      <widget name="hint" position="28,448" size="984,32" font="Regular;17" foregroundColor="#94a3b8" transparent="1" />
      <widget source="key_red" render="Label" position="28,494" size="210,46" font="Regular;19" halign="center" valign="center" backgroundColor="#991b1b" foregroundColor="#ffffff" />
      <widget source="key_green" render="Label" position="254,494" size="420,46" font="Regular;19" halign="center" valign="center" backgroundColor="#166534" foregroundColor="#ffffff" />
      <widget source="key_yellow" render="Label" position="690,494" size="322,46" font="Regular;19" halign="center" valign="center" backgroundColor="#a16207" foregroundColor="#ffffff" />
    </screen>
    """

    def __init__(self, session, existing=None):
        self._fhd = _is_fhd()
        self.skin = self._SKIN_FHD if self._fhd else self._SKIN_HD
        Screen.__init__(self, session)
        self.existing = existing if isinstance(existing, dict) else {}
        self._job = _MainThreadJobRunner()
        mode_choices = [("xtream", "Xtream Codes (Server / User / Pass)"), ("m3u_url", "M3U / M3U8 URL")]
        role_choices = [("primary", "Primary Server (أساسي)"), ("backup", "Backup Fallback Server (احتياطي)")]
        out_choices = [("ts", "MPEG-TS (.ts)"), ("m3u8", "HLS (.m3u8)")]
        self.cfg_name = ConfigText(default=_safe_str(self.existing.get("name"), "My IPTV"), fixed_size=False)
        self.cfg_mode = ConfigSelection(
            default=_safe_choice(self.existing.get("mode"), mode_choices, "xtream"),
            choices=mode_choices,
        )
        self.cfg_role = ConfigSelection(
            default=_safe_choice(self.existing.get("role"), role_choices, "primary"),
            choices=role_choices,
        )
        # Stacked fields: Server/Host -> Username -> Password
        self.cfg_server = ConfigText(default=_safe_str(self.existing.get("server"), "http://"), fixed_size=False)
        self.cfg_user = ConfigText(default=_safe_str(self.existing.get("username"), ""), fixed_size=False)
        self.cfg_pass = ConfigPassword(default=_safe_str(self.existing.get("password"), ""))
        self.cfg_output = ConfigSelection(
            default=_safe_choice(self.existing.get("output"), out_choices, "ts"),
            choices=out_choices,
        )
        self.cfg_m3u = ConfigText(default=_safe_str(self.existing.get("m3u_url"), "http://"), fixed_size=False)

        self.list = []
        ConfigListScreen.__init__(self, self.list, session=session, on_change=self._rebuild)
        self["logo"] = Pixmap()
        is_edit = bool(self.existing.get("id"))
        self["title"] = Label("Edit Server / Bouquet" if is_edit else "Add New Server / Playlist")
        self["subtitle"] = Label("Mizou IPTV Bouquet v%s  -  Server URL, Username & Password or M3U URL" % get_current_version())
        self["hint"] = Label("Press Green (Download Channels) to save & fetch channels immediately.")
        self["key_red"] = StaticText("Cancel")
        self["key_green"] = StaticText("Download Channels")
        self["key_yellow"] = StaticText("Save Only")
        self["actions"] = ActionMap(["ColorActions", "SetupActions", "OkCancelActions"], {
            "cancel": self._cancel,
            "red": self._cancel,
            "green": self.saveAndUpdate,
            "ok": self.saveAndUpdate,
            "yellow": self.saveOnly,
        }, -1)
        self._rebuild()
        self.onLayoutFinish.append(self._onLayout)

    def _onLayout(self):
        _load_logo(self["logo"], self._fhd)

    def _closeOk(self, *_args):
        self.close(True)

    def _cancel(self):
        self._job.stop()
        self.close()

    def _rebuild(self):
        try:
            entries = [
                getConfigListEntry("Bouquet Name (اسم الباقة)", self.cfg_name),
                getConfigListEntry("Source Type (النوع)", self.cfg_mode),
                getConfigListEntry("Server Role (أساسي / احتياطي)", self.cfg_role),
            ]
            if self.cfg_mode.value == "xtream":
                entries.extend([
                    getConfigListEntry("Server URL / Host (السيرفر والهوست)", self.cfg_server),
                    getConfigListEntry("Username (اسم المستخدم)", self.cfg_user),
                    getConfigListEntry("Password (كلمة المرور)", self.cfg_pass),
                    getConfigListEntry("Stream Output (صيغة البث)", self.cfg_output),
                ])
            else:
                entries.append(getConfigListEntry("M3U / M3U8 URL (رابط القائمة)", self.cfg_m3u))
            if "config" in self:
                self["config"].list = entries
                self["config"].setList(entries)
        except Exception:
            _log_crash("MizouIPTVAddScreen._rebuild")

    def _collect(self):
        name = self.cfg_name.value.strip() or "My IPTV"
        return {
            "id": self.existing.get("id") or "",
            "name": name,
            "mode": self.cfg_mode.value,
            "role": self.cfg_role.value,
            "server": self.cfg_server.value.strip(),
            "username": self.cfg_user.value.strip(),
            "password": self.cfg_pass.value,
            "output": self.cfg_output.value,
            "m3u_url": self.cfg_m3u.value.strip(),
            "selected_categories": self.existing.get("selected_categories") or [],
        }

    def saveOnly(self):
        entry = self._collect()
        upsert_source(entry)
        self._job.stop()
        self.close(True)

    def saveAndUpdate(self):
        entry = self._collect()
        saved = upsert_source(entry)
        self.existing = saved
        self["hint"].setText("Downloading channels from server... Please wait.")

        def _done(res):
            reload_enigma2_bouquets()
            msg = "Loaded %s channels for %s!\nPicons & EPG Pro Mizou1984 syncing in background." % (
                _fmt_num(res["channels"]), saved.get("name") or "bouquet"
            )
            self.session.openWithCallback(self._closeOk, MessageBox, msg, MessageBox.TYPE_INFO, timeout=7)

        def _err(exc):
            self["hint"].setText("Failed: %s" % str(exc)[:90])
            self.session.open(
                MessageBox,
                "Saved, but could not download channels:\n%s\n\nCheck /tmp/mizou_iptv.log" % exc,
                MessageBox.TYPE_ERROR,
                timeout=12,
            )

        self._job.start(lambda: run_update(saved["id"], skip_reload=True, defer_side_effects=True), _done, _err)


class MizouIPTVSettingsScreen(ConfigListScreen, Screen):
    _SKIN_FHD = """
    <screen name="MizouIPTVSettingsScreen" position="center,center" size="1600,868" title="Settings (MENU) - Mizou IPTV Bouquet v2.1.2" flags="wfNoBorder" backgroundColor="#0b1117">
      <eLabel position="0,0" size="1600,116" backgroundColor="#101925" zPosition="-1" />
      <eLabel position="0,116" size="1600,2" backgroundColor="#1e3a5f" zPosition="1" />
      <widget name="logo" position="32,18" size="200,80" alphatest="blend" />
      <widget name="title" position="252,22" size="1300,40" font="Regular;32" foregroundColor="#f8fafc" transparent="1" />
      <widget name="subtitle" position="252,66" size="1300,32" font="Regular;22" foregroundColor="#38bdf8" transparent="1" />
      <widget name="config" position="44,140" size="1512,626" itemHeight="50" scrollbarMode="showOnDemand" backgroundColor="#0d1520" />
      <widget source="key_red" render="Label" position="44,788" size="320,58" font="Regular;24" halign="center" valign="center" backgroundColor="#991b1b" foregroundColor="#ffffff" />
      <widget source="key_green" render="Label" position="394,788" size="560,58" font="Regular;24" halign="center" valign="center" backgroundColor="#166534" foregroundColor="#ffffff" />
      <widget source="key_yellow" render="Label" position="984,788" size="572,58" font="Regular;24" halign="center" valign="center" backgroundColor="#a16207" foregroundColor="#ffffff" />
    </screen>
    """
    _SKIN_HD = """
    <screen name="MizouIPTVSettingsScreen" position="center,center" size="1060,600" title="Settings (MENU) - Mizou IPTV Bouquet v2.1.2" flags="wfNoBorder" backgroundColor="#0b1117">
      <eLabel position="0,0" size="1060,76" backgroundColor="#101925" zPosition="-1" />
      <eLabel position="0,76" size="1060,2" backgroundColor="#1e3a5f" zPosition="1" />
      <widget name="logo" position="20,18" size="100,40" alphatest="blend" />
      <widget name="title" position="138,12" size="888,30" font="Regular;24" foregroundColor="#f8fafc" transparent="1" />
      <widget name="subtitle" position="138,44" size="888,24" font="Regular;17" foregroundColor="#38bdf8" transparent="1" />
      <widget name="config" position="28,92" size="1004,428" itemHeight="38" scrollbarMode="showOnDemand" backgroundColor="#0d1520" />
      <widget source="key_red" render="Label" position="28,536" size="220,46" font="Regular;19" halign="center" valign="center" backgroundColor="#991b1b" foregroundColor="#ffffff" />
      <widget source="key_green" render="Label" position="264,536" size="370,46" font="Regular;19" halign="center" valign="center" backgroundColor="#166534" foregroundColor="#ffffff" />
      <widget source="key_yellow" render="Label" position="650,536" size="382,46" font="Regular;19" halign="center" valign="center" backgroundColor="#a16207" foregroundColor="#ffffff" />
    </screen>
    """

    def __init__(self, session):
        self._fhd = _is_fhd()
        self.skin = self._SKIN_FHD if self._fhd else self._SKIN_HD
        Screen.__init__(self, session)
        self._job = _MainThreadJobRunner()
        cfg = load_config()
        bq = _safe_section(cfg, "bouquet")
        epg = _safe_section(cfg, "epg_pro_mizou1984")
        tr = _safe_section(cfg, "epg_translator_ai")
        cln = _safe_section(cfg, "stream_cleaner")
        fav = _safe_section(cfg, "smart_favorites")
        pic = _safe_section(cfg, "picons")
        sch = _safe_section(cfg, "schedule")
        web = _safe_section(cfg, "web_server")
        upd = _safe_section(cfg, "auto_update")

        stype_choices = [
            ("4097", "4097 - GStreamer"), ("5002", "5002 - Exteplayer3"),
            ("5001", "5001 - GSTPlayer"), ("1", "1 - DVB"),
        ]
        layout_choices = [
            ("single_marked", "Single Bouquet with Group Markers"),
            ("per_category", "Separate Bouquet per Category"),
        ]
        interval_choices = [
            ("6h", "Every 6 hours"), ("12h", "Every 12 hours"),
            ("24h", "Daily (04:30)"), ("weekly", "Weekly"),
        ]
        pic_name_choices = [
            ("service_ref", "Service Reference (4097_0_1_...)"),
            ("snp", "Channel Name (SNP)"),
        ]
        probe_choices = [
            ("sample", "Fast Sample Probe (Recommended)"),
            ("full", "Full Stream Probe (Slower)"),
            ("off", "Disabled"),
        ]

        self.c_stype = ConfigSelection(default=_safe_choice(bq.get("stream_type"), stype_choices, "4097"), choices=stype_choices)
        self.c_layout = ConfigSelection(default=_safe_choice(bq.get("layout"), layout_choices, "single_marked"), choices=layout_choices)
        self.c_cron_on = ConfigYesNo(default=bool(sch.get("enabled", True)))
        self.c_interval = ConfigSelection(default=_safe_choice(sch.get("interval"), interval_choices, "24h"), choices=interval_choices)
        self.c_boot = ConfigYesNo(default=bool(sch.get("update_on_boot", False)))
        self.c_epg_on = ConfigYesNo(default=bool(epg.get("enabled", True)))
        self.c_epg_dir = ConfigText(default=_safe_str(epg.get("data_dir"), "/etc/enigma2/epgpro"), fixed_size=False)
        self.c_epg_trig = ConfigYesNo(default=bool(epg.get("auto_trigger_after_update", True)))
        self.c_sqlite_on = ConfigYesNo(default=bool(epg.get("shared_sqlite_enabled", True)))
        self.c_sqlite_path = ConfigText(default=_safe_str(epg.get("shared_sqlite_path"), "/etc/enigma2/epgpro/mizou_epg_bridge.db"), fixed_size=False)
        self.c_tr_on = ConfigYesNo(default=bool(tr.get("enabled", True)))
        self.c_probe_mode = ConfigSelection(default=_safe_choice(cln.get("probe_mode"), probe_choices, "sample"), choices=probe_choices)
        self.c_unified_on = ConfigYesNo(default=bool(cln.get("unified_fallback_enabled", True)))
        self.c_fav_on = ConfigYesNo(default=bool(fav.get("enabled", True)))
        self.c_fav_kw = ConfigText(default=_safe_str(fav.get("keywords"), "beIN, MBC, SSC, Canal+"), fixed_size=False)
        self.c_pic_on = ConfigYesNo(default=bool(pic.get("enabled", True)))
        self.c_pic_dir = ConfigText(default=_safe_str(pic.get("target_path"), "/usr/share/enigma2/picon"), fixed_size=False)
        self.c_pic_name = ConfigSelection(default=_safe_choice(pic.get("naming"), pic_name_choices, "service_ref"), choices=pic_name_choices)
        self.c_web_auto = ConfigYesNo(default=bool(web.get("enabled", True)))
        self.c_web_port = ConfigInteger(default=_safe_int(web.get("port"), 8099, 1024, 65535), limits=(1024, 65535))
        self.c_upd_check = ConfigYesNo(default=bool(upd.get("auto_check_on_start", True)))

        entries = [
            getConfigListEntry("Stream Engine (مشغل البث)", self.c_stype),
            getConfigListEntry("Bouquet Layout (تقسيم الباقات)", self.c_layout),
            getConfigListEntry("Periodic Auto-Update (تحديث دوري)", self.c_cron_on),
            getConfigListEntry("Update Interval (معدل التحديث)", self.c_interval),
            getConfigListEntry("Update on Boot (تحديث عند التشغيل)", self.c_boot),
            getConfigListEntry("EPG Pro Mizou1984 Enabled", self.c_epg_on),
            getConfigListEntry("EPG Pro Data Directory", self.c_epg_dir),
            getConfigListEntry("Trigger EPG Refresh After Update", self.c_epg_trig),
            getConfigListEntry("Shared SQLite Bridge (EPG Pro + AI)", self.c_sqlite_on),
            getConfigListEntry("Shared SQLite DB Path", self.c_sqlite_path),
            getConfigListEntry("EPG Translator AI mizou1984 Link", self.c_tr_on),
            getConfigListEntry("Dead Stream Auto-Cleaner", self.c_probe_mode),
            getConfigListEntry("Unified Smart Fallback Bouquet", self.c_unified_on),
            getConfigListEntry("Smart Favorites Bouquet", self.c_fav_on),
            getConfigListEntry("Smart Favorites Keywords", self.c_fav_kw),
            getConfigListEntry("Auto-Download Picons (الشعارات)", self.c_pic_on),
            getConfigListEntry("Picon Folder Path", self.c_pic_dir),
            getConfigListEntry("Picon Naming Mode", self.c_pic_name),
            getConfigListEntry("Start PC Web Panel Automatically", self.c_web_auto),
            getConfigListEntry("PC Web Panel Port", self.c_web_port),
            getConfigListEntry("Notify Plugin Update on Start", self.c_upd_check),
        ]
        self.list = entries
        ConfigListScreen.__init__(self, entries, session=session)
        self["logo"] = Pixmap()
        self["title"] = Label("Plugin Settings (MENU)")
        self["subtitle"] = Label("Mizou IPTV Bouquet v%s  -  EPG Pro Mizou1984 | Picons | Cron | Auto-Update" % get_current_version())
        self["key_red"] = StaticText("Cancel")
        self["key_green"] = StaticText("Save Settings")
        self["key_yellow"] = StaticText("Auto-Update Plugin")
        self["actions"] = ActionMap(["ColorActions", "SetupActions", "OkCancelActions"], {
            "cancel": self._cancel,
            "red": self._cancel,
            "green": self.save,
            "ok": self.save,
            "yellow": self.runAutoUpdate,
        }, -1)
        self.onLayoutFinish.append(self._onLayout)

    def _onLayout(self):
        _load_logo(self["logo"], self._fhd)

    def _closeNow(self, *_args):
        self.close()

    def _cancel(self):
        self._job.stop()
        self.close()

    def _restartGuiPrompt(self, answer):
        if answer and TryQuitMainloop is not None:
            self.session.open(TryQuitMainloop, 3)

    def runAutoUpdate(self):
        def _checked(info):
            if not info.get("has_update"):
                self.session.open(
                    MessageBox,
                    "Plugin is already up to date (v%s)." % info.get("current", get_current_version()),
                    MessageBox.TYPE_INFO,
                    timeout=6,
                )
                return

            def _do_install(answer):
                if not answer:
                    return
                started = self._job.start(
                    apply_update,
                    lambda res: self.session.openWithCallback(
                        self._restartGuiPrompt,
                        MessageBox,
                        "Updated v%s -> v%s (%d files).\nRestart Enigma2 GUI now to apply?" % (
                            res["current"], res["latest"], res["updated_files"]
                        ),
                        MessageBox.TYPE_YESNO,
                    ),
                    lambda exc: self.session.open(MessageBox, "Auto-update failed: %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=12),
                )
                if not started:
                    self.session.open(MessageBox, "Another task is still running. Please wait and try again.", MessageBox.TYPE_INFO, timeout=5)

            self.session.openWithCallback(
                _do_install,
                MessageBox,
                "New update available: v%s (current v%s).\nInstall automatic update now?" % (
                    info["latest"], info["current"]
                ),
                MessageBox.TYPE_YESNO,
            )

        started = self._job.start(
            check_for_update,
            _checked,
            lambda exc: self.session.open(MessageBox, "Could not check for updates: %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=10),
        )
        if not started:
            self.session.open(MessageBox, "Another task is still running. Please wait.", MessageBox.TYPE_INFO, timeout=4)

    def save(self):
        try:
            cfg = load_config()
            cfg.setdefault("bouquet", {})["stream_type"] = self.c_stype.value
            cfg["bouquet"]["layout"] = self.c_layout.value
            cfg.setdefault("schedule", {})["enabled"] = self.c_cron_on.value
            cfg["schedule"]["interval"] = self.c_interval.value
            cfg["schedule"]["update_on_boot"] = self.c_boot.value
            cfg.setdefault("epg_pro_mizou1984", {})["enabled"] = self.c_epg_on.value
            cfg["epg_pro_mizou1984"]["data_dir"] = _safe_str(self.c_epg_dir.value, "/etc/enigma2/epgpro").strip()
            cfg["epg_pro_mizou1984"]["auto_trigger_after_update"] = self.c_epg_trig.value
            cfg["epg_pro_mizou1984"]["shared_sqlite_enabled"] = self.c_sqlite_on.value
            cfg["epg_pro_mizou1984"]["shared_sqlite_path"] = _safe_str(self.c_sqlite_path.value, "/etc/enigma2/epgpro/mizou_epg_bridge.db").strip()
            cfg.setdefault("epg_translator_ai", {})["enabled"] = self.c_tr_on.value
            cfg["epg_translator_ai"]["auto_trigger_after_update"] = self.c_tr_on.value
            cfg.setdefault("stream_cleaner", {})["probe_mode"] = self.c_probe_mode.value
            cfg["stream_cleaner"]["enabled"] = self.c_probe_mode.value != "off"
            cfg["stream_cleaner"]["unified_fallback_enabled"] = self.c_unified_on.value
            cfg.setdefault("smart_favorites", {})["enabled"] = self.c_fav_on.value
            cfg["smart_favorites"]["keywords"] = _safe_str(self.c_fav_kw.value, "beIN, MBC, SSC, Canal+").strip()
            cfg.setdefault("picons", {})["enabled"] = self.c_pic_on.value
            cfg["picons"]["target_path"] = _safe_str(self.c_pic_dir.value, "/usr/share/enigma2/picon").strip()
            cfg["picons"]["naming"] = self.c_pic_name.value
            cfg.setdefault("web_server", {})["enabled"] = self.c_web_auto.value
            cfg["web_server"]["port"] = self.c_web_port.value
            cfg.setdefault("auto_update", {})["auto_check_on_start"] = self.c_upd_check.value
            save_config(cfg)
            sync_cron_job(cfg)
            self._job.stop()
            self.session.openWithCallback(self._closeNow, MessageBox, "Settings saved & Cron updated.", MessageBox.TYPE_INFO, timeout=5)
        except Exception as exc:
            _log_crash("MizouIPTVSettingsScreen.save")
            self.session.open(MessageBox, "Could not save settings: %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=10)


class MizouIPTVBouquetScreen(Screen):
    _SKIN_FHD = """
    <screen name="MizouIPTVBouquetScreen" position="center,center" size="1720,900" title="Mizou IPTV Bouquet v2.1.2" flags="wfNoBorder" backgroundColor="#0b1117">
      <eLabel position="0,0" size="1720,118" backgroundColor="#101925" zPosition="-1" />
      <eLabel position="0,118" size="1720,2" backgroundColor="#1e3a5f" zPosition="1" />
      <widget name="logo" position="32,19" size="200,80" alphatest="blend" />
      <widget name="title" position="254,20" size="840,44" font="Regular;34" foregroundColor="#f8fafc" transparent="1" />
      <widget name="header" position="254,68" size="1020,32" font="Regular;22" foregroundColor="#38bdf8" transparent="1" />
      <widget name="shortcuts" position="1120,26" size="564,34" font="Regular;20" halign="right" foregroundColor="#94a3b8" transparent="1" />
      <eLabel position="36,136" size="1648,44" backgroundColor="#142030" zPosition="-1" />
      <eLabel position="64,136" size="760,44" text="SERVER / BOUQUET" font="Regular;19" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <eLabel position="856,136" size="150,44" text="TYPE" font="Regular;19" halign="center" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <eLabel position="1046,136" size="220,44" text="CHANNELS" font="Regular;19" halign="center" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <eLabel position="1296,136" size="360,44" text="LAST UPDATED" font="Regular;19" halign="right" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <widget name="bouquets" position="36,184" size="1648,576" scrollbarMode="showOnDemand" backgroundColor="#0b1117" />
      <eLabel position="36,768" size="1648,1" backgroundColor="#1f2e40" />
      <widget name="footer" position="36,776" size="1648,34" font="Regular;21" foregroundColor="#94a3b8" transparent="1" />
      <widget source="key_red" render="Label" position="36,820" size="340,60" font="Regular;24" halign="center" valign="center" backgroundColor="#991b1b" foregroundColor="#ffffff" />
      <widget source="key_green" render="Label" position="406,820" size="400,60" font="Regular;24" halign="center" valign="center" backgroundColor="#166534" foregroundColor="#ffffff" />
      <widget source="key_yellow" render="Label" position="836,820" size="430,60" font="Regular;24" halign="center" valign="center" backgroundColor="#a16207" foregroundColor="#ffffff" />
      <widget source="key_blue" render="Label" position="1296,820" size="388,60" font="Regular;24" halign="center" valign="center" backgroundColor="#1d4ed8" foregroundColor="#ffffff" />
    </screen>
    """
    _SKIN_HD = """
    <screen name="MizouIPTVBouquetScreen" position="center,center" size="1140,620" title="Mizou IPTV Bouquet v2.1.2" flags="wfNoBorder" backgroundColor="#0b1117">
      <eLabel position="0,0" size="1140,80" backgroundColor="#101925" zPosition="-1" />
      <eLabel position="0,80" size="1140,2" backgroundColor="#1e3a5f" zPosition="1" />
      <widget name="logo" position="24,20" size="100,40" alphatest="blend" />
      <widget name="title" position="140,12" size="570,30" font="Regular;24" foregroundColor="#f8fafc" transparent="1" />
      <widget name="header" position="140,46" size="710,24" font="Regular;16" foregroundColor="#38bdf8" transparent="1" />
      <widget name="shortcuts" position="730,18" size="384,26" font="Regular;15" halign="right" foregroundColor="#94a3b8" transparent="1" />
      <eLabel position="28,94" size="1084,32" backgroundColor="#142030" zPosition="-1" />
      <eLabel position="48,94" size="490,32" text="SERVER / BOUQUET" font="Regular;14" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <eLabel position="556,94" size="112,32" text="TYPE" font="Regular;14" halign="center" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <eLabel position="688,94" size="150,32" text="CHANNELS" font="Regular;14" halign="center" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <eLabel position="854,94" size="238,32" text="LAST UPDATED" font="Regular;14" halign="right" valign="center" foregroundColor="#7d91a6" transparent="1" />
      <widget name="bouquets" position="28,130" size="1084,360" scrollbarMode="showOnDemand" backgroundColor="#0b1117" />
      <eLabel position="28,500" size="1084,1" backgroundColor="#1f2e40" />
      <widget name="footer" position="28,510" size="1084,30" font="Regular;16" foregroundColor="#94a3b8" transparent="1" />
      <widget source="key_red" render="Label" position="28,554" size="220,48" font="Regular;19" halign="center" valign="center" backgroundColor="#991b1b" foregroundColor="#ffffff" />
      <widget source="key_green" render="Label" position="266,554" size="260,48" font="Regular;19" halign="center" valign="center" backgroundColor="#166534" foregroundColor="#ffffff" />
      <widget source="key_yellow" render="Label" position="544,554" size="284,48" font="Regular;19" halign="center" valign="center" backgroundColor="#a16207" foregroundColor="#ffffff" />
      <widget source="key_blue" render="Label" position="846,554" size="266,48" font="Regular;19" halign="center" valign="center" backgroundColor="#1d4ed8" foregroundColor="#ffffff" />
    </screen>
    """

    def __init__(self, session):
        self._fhd = _is_fhd()
        self.skin = self._SKIN_FHD if self._fhd else self._SKIN_HD
        Screen.__init__(self, session)
        self.sources = []
        self._job = _MainThreadJobRunner()
        self._update_job = _MainThreadJobRunner()
        self._layout_checked = False
        self._closed = False
        self._pending_update_info = None
        self["logo"] = Pixmap()
        self["title"] = Label("Mizou IPTV Bouquet  v%s" % get_current_version())
        self["header"] = Label("")
        self["shortcuts"] = Label("OK: Load  ·  0: Edit  ·  MENU: Settings  ·  INFO: Update")
        self["bouquets"] = _ServerCardList([], fhd=self._fhd)
        self["footer"] = Label("")
        self["key_red"] = StaticText("Delete")
        self["key_green"] = StaticText("Add Server")
        self["key_yellow"] = StaticText("Load Channels")
        self["key_blue"] = StaticText("PC Web Entry")
        self["actions"] = ActionMap(["ColorActions", "OkCancelActions", "MenuActions", "EPGSelectActions", "NumberActions"], {
            "cancel": self._close,
            "ok": self.updateSelected,
            "green": self.openAdd,
            "yellow": self.updateSelected,
            "red": self.deleteSelected,
            "blue": self.showWebUrl,
            "menu": self.openSettings,
            "info": self.autoUpdatePlugin,
            "0": self.openEdit,
        }, -1)
        self.refreshList()
        self.onLayoutFinish.append(self._onFirstLayout)

    def _onFirstLayout(self):
        _load_logo(self["logo"], self._fhd)
        if not self._layout_checked:
            self._layout_checked = True
            try:
                if load_config().get("auto_update", {}).get("auto_check_on_start", True):
                    self._checkUpdateOnOpen()
            except Exception:
                pass

    def _close(self):
        self._closed = True
        self._job.stop()
        self._update_job.stop()
        self.close()

    def refreshList(self):
        cfg = load_config()
        self.sources = get_sources(cfg)
        total_ch = sum(int(s.get("channel_count") or 0) for s in self.sources)
        epg_on = bool(cfg.get("epg_pro_mizou1984", {}).get("enabled", True))
        self["title"].setText("Mizou IPTV Bouquet  v%s" % get_current_version())
        self["header"].setText(
            "%d Servers  ·  %s Channels  ·  EPG Pro Mizou1984: %s" % (
                len(self.sources), _fmt_num(total_ch), "ON" if epg_on else "OFF"
            )
        )
        items = []
        if not self.sources:
            items.append(_build_server_entry(None, fhd=self._fhd, alt=False))
        else:
            for idx, s in enumerate(self.sources):
                items.append(_build_server_entry(s, fhd=self._fhd, alt=(idx % 2 == 1)))
        self["bouquets"].setList(items)
        url = get_web_server_url()
        self["footer"].setText(
            ("PC Web Entry: %s  |  0: Edit  |  MENU: Settings  |  INFO: Auto-Update" % url)
            if url else
            "Blue: PC Web Entry  |  0: Edit  |  MENU: Settings  |  INFO: Auto-Update"
        )

    def _current(self):
        return self["bouquets"].getSelectedSource()

    def _onChildClosed(self, *_args):
        self.refreshList()

    def openAdd(self):
        try:
            self.session.openWithCallback(self._onChildClosed, MizouIPTVAddScreen)
        except Exception as exc:
            _log_crash("openAdd")
            self.session.open(MessageBox, "Could not open Add Server screen: %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=12)

    def openEdit(self):
        src = self._current()
        if not src:
            self.openAdd()
            return
        try:
            self.session.openWithCallback(self._onChildClosed, MizouIPTVAddScreen, src)
        except Exception as exc:
            _log_crash("openEdit")
            self.session.open(MessageBox, "Could not open Edit screen: %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=12)

    def openSettings(self):
        try:
            self.session.openWithCallback(self._onChildClosed, MizouIPTVSettingsScreen)
        except Exception as exc:
            _log_crash("openSettings")
            self.session.open(MessageBox, "Could not open Settings (MENU): %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=12)

    def updateSelected(self):
        src = self._current()
        if not src:
            self.openAdd()
            return
        self["footer"].setText("Downloading channels for %s... Please wait." % (src.get("name") or "bouquet"))

        def _done(res):
            reload_enigma2_bouquets()
            self.refreshList()
            msg = "Loaded %s channels for %s!\nPicons & EPG Pro Mizou1984 syncing in background." % (
                _fmt_num(res["channels"]), src.get("name")
            )
            self.session.open(MessageBox, msg, MessageBox.TYPE_INFO, timeout=7)

        def _err(exc):
            self.refreshList()
            self.session.open(
                MessageBox,
                "Could not load channels for %s:\n%s\n\nCheck /tmp/mizou_iptv.log" % (src.get("name"), exc),
                MessageBox.TYPE_ERROR,
                timeout=12,
            )

        started = self._job.start(lambda: run_update(src["id"], skip_reload=True, defer_side_effects=True), _done, _err)
        if not started:
            self["footer"].setText("Channel download already running...")

    def deleteSelected(self):
        src = self._current()
        if not src:
            return
        def _confirm(answer):
            if answer:
                delete_source(src["id"])
                self.refreshList()
        self.session.openWithCallback(_confirm, MessageBox, "Delete server '%s'?" % src.get("name"), MessageBox.TYPE_YESNO)

    def showWebUrl(self):
        try:
            url = start_web_server()
            self.refreshList()
            self.session.open(
                MessageBox,
                "Open this address on your PC or phone browser:\n\n%s\n\nYou can enter Host, Username, Password or M3U URL using your keyboard." % url,
                MessageBox.TYPE_INFO,
                timeout=15,
            )
        except Exception as exc:
            self.session.open(MessageBox, "Could not start PC Web Panel: %s" % exc, MessageBox.TYPE_ERROR, timeout=10)

    def _restartGuiPrompt(self, answer):
        if answer and TryQuitMainloop is not None:
            self.session.open(TryQuitMainloop, 3)

    def _onUpdateApplied(self, res):
        if self._closed:
            return
        try:
            self["title"].setText("Mizou IPTV Bouquet  v%s  (Restart GUI)" % res["latest"])
            self.refreshList()
            self.session.openWithCallback(
                self._restartGuiPrompt,
                MessageBox,
                "Updated v%s -> v%s (%d files).\nRestart Enigma2 GUI now to apply?" % (
                    res["current"], res["latest"], res["updated_files"]
                ),
                MessageBox.TYPE_YESNO,
            )
        except Exception:
            _log_crash("onUpdateApplied")

    def _onUpdateApplyError(self, exc):
        if self._closed:
            return
        try:
            self.refreshList()
            self.session.open(
                MessageBox,
                "Auto-update failed: %s\n\nCheck /tmp/mizou_iptv.log" % exc,
                MessageBox.TYPE_ERROR,
                timeout=12,
            )
        except Exception:
            _log_crash("onUpdateApplyError")

    def _onUpdateConfirmInstall(self, answer):
        if not answer or self._closed:
            return
        info = self._pending_update_info or {}
        latest = str(info.get("latest") or "")
        self["footer"].setText("Downloading & verifying v%s..." % latest)
        started = self._update_job.start(
            apply_update,
            self._onUpdateApplied,
            self._onUpdateApplyError,
        )
        if not started:
            self["footer"].setText("Update already running...")

    def _promptInstallUpdate(self, info):
        if self._closed or not isinstance(info, dict):
            return
        self._pending_update_info = info
        self.session.openWithCallback(
            self._onUpdateConfirmInstall,
            MessageBox,
            "New update available!\n\nVersion: v%s  (current: v%s)\nDo you want to download and install it now?" % (
                info.get("latest", ""), info.get("current", get_current_version())
            ),
            MessageBox.TYPE_YESNO,
        )

    def _onAutoUpdateFound(self, info):
        if self._closed or not isinstance(info, dict):
            return
        if info.get("has_update"):
            latest = str(info.get("latest") or "")
            try:
                self["footer"].setText("Update v%s available! Press INFO to install." % latest)
            except Exception:
                pass
            if latest and _UPDATE_STATE.get("prompted_version") != latest:
                _UPDATE_STATE["prompted_version"] = latest
                self._promptInstallUpdate(info)

    def _onAutoUpdateCheckError(self, _exc):
        # Never interrupt or crash the user if GitHub is unreachable during startup check
        return

    def _checkUpdateOnOpen(self):
        self._update_job.start(
            check_for_update,
            self._onAutoUpdateFound,
            self._onAutoUpdateCheckError,
        )

    def _onUpdateChecked(self, info):
        if self._closed:
            return
        self.refreshList()
        if not isinstance(info, dict) or not info.get("has_update"):
            self.session.open(
                MessageBox,
                "Mizou IPTV Bouquet is up to date (v%s)." % (
                    (info or {}).get("current", get_current_version()) if isinstance(info, dict) else get_current_version()
                ),
                MessageBox.TYPE_INFO,
                timeout=6,
            )
            return
        self._promptInstallUpdate(info)

    def _onUpdateCheckError(self, exc):
        if self._closed:
            return
        self.refreshList()
        self.session.open(
            MessageBox,
            "Could not check for updates: %s\n\nCheck /tmp/mizou_iptv.log" % exc,
            MessageBox.TYPE_ERROR,
            timeout=10,
        )

    def autoUpdatePlugin(self):
        self["footer"].setText("Checking GitHub for updates...")
        started = self._update_job.start(
            check_for_update,
            self._onUpdateChecked,
            self._onUpdateCheckError,
        )
        if not started:
            self["footer"].setText("Update check already running...")


_BOOT_JOB = None


def _background_tick():
    global _BOOT_JOB
    if _BOOT_JOB is None:
        _BOOT_JOB = _MainThreadJobRunner()
    _BOOT_JOB.start(
        lambda: run_update(skip_reload=True, defer_side_effects=True),
        lambda _res: reload_enigma2_bouquets(),
    )


def on_autostart(reason, **kwargs):
    global _AUTO_TIMER
    if reason == 0:
        try:
            cfg = load_config()
            if cfg.get("web_server", {}).get("enabled", True):
                try:
                    start_web_server(cfg.get("web_server", {}).get("port"))
                except Exception:
                    pass
            if cfg.get("schedule", {}).get("update_on_boot", False):
                _AUTO_TIMER = eTimer()
                try:
                    _AUTO_TIMER.callback.append(_background_tick)
                except AttributeError:
                    _AUTO_TIMER.timeout.get().append(_background_tick)
                _AUTO_TIMER.start(30000, True)
        except Exception:
            pass


def main(session, **kwargs):
    session.open(MizouIPTVBouquetScreen)


def Plugins(**kwargs):
    return [
        PluginDescriptor(
            name="Mizou IPTV Bouquet",
            description="Multi-Bouquet IPTV Converter (Full HD), PC Web Entry, EPG Pro Mizou1984 & Picons",
            icon="plugin.png",
            where=[PluginDescriptor.WHERE_PLUGINMENU],
            fnc=main,
        ),
        PluginDescriptor(
            where=[PluginDescriptor.WHERE_AUTOSTART],
            fnc=on_autostart,
        ),
    ]
