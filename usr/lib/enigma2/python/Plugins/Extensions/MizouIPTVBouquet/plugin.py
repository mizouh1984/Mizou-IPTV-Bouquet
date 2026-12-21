# -*- coding: utf-8 -*-
"""
Mizou IPTV Bouquet Plugin for Enigma2 (v2.0.2)
- Opens directly to your Bouquets list
- Green button: Add Server / Playlist (stacked Host -> Username -> Password)
- Blue button: PC Web Config Panel (http://<BOX_IP>:8099)
- MENU button: Full Settings (Stream Engine, Cron, EPG Pro Mizou1984, Picons, Auto-Update)
- INFO button: Check & Apply Auto-Update from GitHub
"""
from __future__ import print_function
from Plugins.Plugin import PluginDescriptor
from Screens.Screen import Screen
from Screens.MessageBox import MessageBox
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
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
import threading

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

_AUTO_TIMER = None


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
        if status == "ok" and self._on_done:
            self._on_done(payload)
        elif status == "err" and self._on_error:
            self._on_error(payload)


class MizouIPTVAddScreen(ConfigListScreen, Screen):
    skin = """
    <screen name="MizouIPTVAddScreen" position="center,center" size="820,480" title="Add Server / Playlist — Mizou IPTV Bouquet">
      <widget name="config" position="30,30" size="760,320" itemHeight="40" scrollbarMode="showOnDemand" />
      <widget name="hint" position="30,360" size="760,40" font="Regular;18" foregroundColor="#8ea3b8" />
      <widget source="key_red" render="Label" position="30,415" size="160,44" font="Regular;20" halign="center" valign="center" backgroundColor="#9f1313" />
      <widget source="key_green" render="Label" position="210,415" size="330,44" font="Regular;20" halign="center" valign="center" backgroundColor="#1f771f" />
      <widget source="key_yellow" render="Label" position="560,415" size="230,44" font="Regular;20" halign="center" valign="center" backgroundColor="#a08500" />
    </screen>
    """

    def __init__(self, session, existing=None):
        Screen.__init__(self, session)
        self.existing = existing or {}
        self._job = _MainThreadJobRunner()
        self.cfg_name = ConfigText(default=str(self.existing.get("name") or "My IPTV"), fixed_size=False)
        self.cfg_mode = ConfigSelection(
            default=str(self.existing.get("mode") or "xtream"),
            choices=[("xtream", "Xtream Codes (Server / User / Pass)"), ("m3u_url", "M3U / M3U8 URL")],
        )
        # Stacked fields: Server/Host -> Username -> Password
        self.cfg_server = ConfigText(default=str(self.existing.get("server") or "http://"), fixed_size=False)
        self.cfg_user = ConfigText(default=str(self.existing.get("username") or ""), fixed_size=False)
        self.cfg_pass = ConfigPassword(default=str(self.existing.get("password") or ""))
        self.cfg_output = ConfigSelection(
            default=str(self.existing.get("output") or "ts"),
            choices=[("ts", "MPEG-TS (.ts)"), ("m3u8", "HLS (.m3u8)")],
        )
        self.cfg_m3u = ConfigText(default=str(self.existing.get("m3u_url") or "http://"), fixed_size=False)

        self.list = []
        ConfigListScreen.__init__(self, self.list, session=session, on_change=self._rebuild)
        self["hint"] = Label("Press Green (Download Channels) to save & fetch channels immediately.")
        self["key_red"] = StaticText("Cancel")
        self["key_green"] = StaticText("Download Channels")
        self["key_yellow"] = StaticText("Save Only")
        self["actions"] = ActionMap(["ColorActions", "SetupActions", "CancelActions"], {
            "cancel": self._cancel,
            "red": self._cancel,
            "green": self.saveAndUpdate,
            "ok": self.saveAndUpdate,
            "yellow": self.saveOnly,
        }, -1)
        self._rebuild()

    def _cancel(self):
        self._job.stop()
        self.close()

    def _rebuild(self):
        entries = [
            getConfigListEntry("Bouquet Name (اسم الباقة)", self.cfg_name),
            getConfigListEntry("Source Type (النوع)", self.cfg_mode),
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
        self["config"].list = entries
        self["config"].setList(entries)

    def _collect(self):
        name = self.cfg_name.value.strip() or "My IPTV"
        return {
            "id": self.existing.get("id") or "",
            "name": name,
            "mode": self.cfg_mode.value,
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
            msg = "Loaded %d channels for %s!\nPicons & EPG Pro Mizou1984 syncing in background." % (
                res["channels"], saved.get("name") or "bouquet"
            )
            self.session.openWithCallback(lambda *_: self.close(True), MessageBox, msg, MessageBox.TYPE_INFO, timeout=7)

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
    skin = """
    <screen name="MizouIPTVSettingsScreen" position="center,center" size="840,540" title="Settings (MENU) — Mizou IPTV Bouquet v2.0.2">
      <widget name="config" position="30,30" size="780,410" itemHeight="38" scrollbarMode="showOnDemand" />
      <widget source="key_red" render="Label" position="30,465" size="180,45" font="Regular;20" halign="center" valign="center" backgroundColor="#9f1313" />
      <widget source="key_green" render="Label" position="230,465" size="250,45" font="Regular;20" halign="center" valign="center" backgroundColor="#1f771f" />
      <widget source="key_yellow" render="Label" position="500,465" size="310,45" font="Regular;20" halign="center" valign="center" backgroundColor="#a08500" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self._job = _MainThreadJobRunner()
        cfg = load_config()
        bq = cfg["bouquet"]
        epg = cfg["epg_pro_mizou1984"]
        pic = cfg["picons"]
        sch = cfg["schedule"]
        web = cfg["web_server"]

        self.c_stype = ConfigSelection(default=str(bq.get("stream_type", "4097")), choices=[
            ("4097", "4097 — GStreamer"), ("5002", "5002 — Exteplayer3"),
            ("5001", "5001 — GSTPlayer"), ("1", "1 — DVB"),
        ])
        self.c_layout = ConfigSelection(default=str(bq.get("layout", "single_marked")), choices=[
            ("single_marked", "Single Bouquet with Group Markers"),
            ("per_category", "Separate Bouquet per Category"),
        ])
        self.c_cron_on = ConfigYesNo(default=bool(sch.get("enabled", True)))
        self.c_interval = ConfigSelection(default=str(sch.get("interval", "24h")), choices=[
            ("6h", "Every 6 hours"), ("12h", "Every 12 hours"),
            ("24h", "Daily (04:30)"), ("weekly", "Weekly"),
        ])
        self.c_boot = ConfigYesNo(default=bool(sch.get("update_on_boot", False)))
        self.c_epg_on = ConfigYesNo(default=bool(epg.get("enabled", True)))
        self.c_epg_dir = ConfigText(default=str(epg.get("data_dir", "/etc/enigma2/epgpro")), fixed_size=False)
        self.c_epg_trig = ConfigYesNo(default=bool(epg.get("auto_trigger_after_update", True)))
        self.c_pic_on = ConfigYesNo(default=bool(pic.get("enabled", True)))
        self.c_pic_dir = ConfigText(default=str(pic.get("target_path", "/usr/share/enigma2/picon")), fixed_size=False)
        self.c_pic_name = ConfigSelection(default=str(pic.get("naming", "service_ref")), choices=[
            ("service_ref", "Service Reference (4097_0_1_...)"),
            ("snp", "Channel Name (SNP)"),
        ])
        self.c_web_auto = ConfigYesNo(default=bool(web.get("enabled", True)))
        self.c_web_port = ConfigInteger(default=int(web.get("port", 8099)), limits=(1024, 65535))
        upd = cfg.get("auto_update", {})
        self.c_upd_check = ConfigYesNo(default=bool(upd.get("auto_check_on_start", False)))

        entries = [
            getConfigListEntry("Stream Engine (مشغل البث)", self.c_stype),
            getConfigListEntry("Bouquet Layout (تقسيم الباقات)", self.c_layout),
            getConfigListEntry("Periodic Auto-Update (تحديث دوري)", self.c_cron_on),
            getConfigListEntry("Update Interval (معدل التحديث)", self.c_interval),
            getConfigListEntry("Update on Boot (تحديث عند التشغيل)", self.c_boot),
            getConfigListEntry("EPG Pro Mizou1984 Enabled", self.c_epg_on),
            getConfigListEntry("EPG Pro Data Directory", self.c_epg_dir),
            getConfigListEntry("Trigger EPG Refresh After Update", self.c_epg_trig),
            getConfigListEntry("Auto-Download Picons (الشعارات)", self.c_pic_on),
            getConfigListEntry("Picon Folder Path", self.c_pic_dir),
            getConfigListEntry("Picon Naming Mode", self.c_pic_name),
            getConfigListEntry("Start PC Web Panel Automatically", self.c_web_auto),
            getConfigListEntry("PC Web Panel Port", self.c_web_port),
            getConfigListEntry("Auto-Check Plugin Updates (فحص تحديث البلوقن)", self.c_upd_check),
        ]
        ConfigListScreen.__init__(self, entries, session=session)
        self["key_red"] = StaticText("Cancel")
        self["key_green"] = StaticText("Save Settings")
        self["key_yellow"] = StaticText("Auto-Update Plugin")
        self["actions"] = ActionMap(["ColorActions", "SetupActions", "CancelActions"], {
            "cancel": self._cancel,
            "red": self._cancel,
            "green": self.save,
            "ok": self.save,
            "yellow": self.runAutoUpdate,
        }, -1)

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
                "New version available: v%s (current v%s).\nInstall automatic update now?" % (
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
        cfg = load_config()
        cfg["bouquet"]["stream_type"] = self.c_stype.value
        cfg["bouquet"]["layout"] = self.c_layout.value
        cfg["schedule"]["enabled"] = self.c_cron_on.value
        cfg["schedule"]["interval"] = self.c_interval.value
        cfg["schedule"]["update_on_boot"] = self.c_boot.value
        cfg["epg_pro_mizou1984"]["enabled"] = self.c_epg_on.value
        cfg["epg_pro_mizou1984"]["data_dir"] = self.c_epg_dir.value.strip()
        cfg["epg_pro_mizou1984"]["auto_trigger_after_update"] = self.c_epg_trig.value
        cfg["picons"]["enabled"] = self.c_pic_on.value
        cfg["picons"]["target_path"] = self.c_pic_dir.value.strip()
        cfg["picons"]["naming"] = self.c_pic_name.value
        cfg["web_server"]["enabled"] = self.c_web_auto.value
        cfg["web_server"]["port"] = self.c_web_port.value
        cfg["auto_update"]["auto_check_on_start"] = self.c_upd_check.value
        save_config(cfg)
        sync_cron_job(cfg)
        self._job.stop()
        self.session.openWithCallback(lambda *_: self.close(), MessageBox, "Settings saved & Cron updated.", MessageBox.TYPE_INFO, timeout=5)


class MizouIPTVBouquetScreen(Screen):
    skin = """
    <screen name="MizouIPTVBouquetScreen" position="center,center" size="860,520" title="Mizou IPTV Bouquet v2.0.2 — Bouquets">
      <widget name="header" position="30,20" size="800,34" font="Regular;20" foregroundColor="#38bdf8" />
      <widget name="bouquets" position="30,65" size="800,320" itemHeight="44" scrollbarMode="showOnDemand" />
      <widget name="footer" position="30,395" size="800,34" font="Regular;18" foregroundColor="#8ea3b8" />
      <widget source="key_red" render="Label" position="30,445" size="150,45" font="Regular;19" halign="center" valign="center" backgroundColor="#9f1313" />
      <widget source="key_green" render="Label" position="195,445" size="195,45" font="Regular;19" halign="center" valign="center" backgroundColor="#1f771f" />
      <widget source="key_yellow" render="Label" position="405,445" size="225,45" font="Regular;19" halign="center" valign="center" backgroundColor="#a08500" />
      <widget source="key_blue" render="Label" position="645,445" size="185,45" font="Regular;19" halign="center" valign="center" backgroundColor="#1d4ed8" />
    </screen>
    """

    def __init__(self, session):
        Screen.__init__(self, session)
        self.sources = []
        self._job = _MainThreadJobRunner()
        self._update_job = _MainThreadJobRunner()
        self["header"] = Label("Mizou IPTV v%s (OK/Yellow: Load Channels · 0: Edit · MENU: Settings · INFO: Update)" % get_current_version())
        self["bouquets"] = MenuList([])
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
        try:
            if load_config().get("auto_update", {}).get("auto_check_on_start", False):
                self._checkUpdateSilent()
        except Exception:
            pass

    def _close(self):
        self._job.stop()
        self._update_job.stop()
        self.close()

    def refreshList(self):
        self.sources = get_sources()
        items = []
        if not self.sources:
            items.append(("No bouquets yet — Press Green (Add Server) or Blue (PC Web Entry)", None))
        else:
            for s in self.sources:
                mode_tag = "Xtream" if s.get("mode") == "xtream" else "M3U"
                cnt = s.get("channel_count") or 0
                upd = s.get("last_updated") or "not updated"
                label = "%s   [%s | %d ch | %s]" % (s.get("name") or s.get("id"), mode_tag, cnt, upd)
                items.append((label, s))
        self["bouquets"].setList(items)
        url = get_web_server_url()
        self["footer"].setText(
            ("PC Entry: %s  |  0: Edit  |  MENU: Settings  |  INFO: Auto-Update" % url) if url else "Blue: PC Web  |  0: Edit  |  MENU: Settings  |  INFO: Auto-Update"
        )

    def _current(self):
        cur = self["bouquets"].getCurrent()
        return cur[1] if cur else None

    def openAdd(self):
        self.session.openWithCallback(lambda *_: self.refreshList(), MizouIPTVAddScreen)

    def openEdit(self):
        src = self._current()
        if not src:
            self.openAdd()
            return
        self.session.openWithCallback(lambda *_: self.refreshList(), MizouIPTVAddScreen, src)

    def openSettings(self):
        self.session.openWithCallback(lambda *_: self.refreshList(), MizouIPTVSettingsScreen)

    def updateSelected(self):
        src = self._current()
        if not src:
            self.openAdd()
            return
        self["footer"].setText("Downloading channels for %s... Please wait." % (src.get("name") or "bouquet"))

        def _done(res):
            reload_enigma2_bouquets()
            self.refreshList()
            msg = "Loaded %d channels for %s!\nPicons & EPG Pro Mizou1984 syncing in background." % (
                res["channels"], src.get("name")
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
        self.session.openWithCallback(_confirm, MessageBox, "Delete bouquet '%s'?" % src.get("name"), MessageBox.TYPE_YESNO)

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

    def _checkUpdateSilent(self):
        def _found(info):
            if info.get("has_update"):
                self["footer"].setText("Update v%s available! Press INFO to auto-update." % info["latest"])
        self._update_job.start(check_for_update, _found)

    def autoUpdatePlugin(self):
        self["footer"].setText("Checking GitHub for updates...")

        def _checked(info):
            self.refreshList()
            if not info.get("has_update"):
                self.session.open(
                    MessageBox,
                    "Mizou IPTV Bouquet is up to date (v%s)." % info.get("current", get_current_version()),
                    MessageBox.TYPE_INFO,
                    timeout=6,
                )
                return

            def _do_install(answer):
                if not answer:
                    return
                self["footer"].setText("Downloading & verifying v%s..." % info["latest"])
                started = self._update_job.start(
                    apply_update,
                    lambda res: (
                        self["header"].setText("Mizou IPTV v%s (Restart GUI to finish update)" % res["latest"]),
                        self.refreshList(),
                        self.session.openWithCallback(
                            self._restartGuiPrompt,
                            MessageBox,
                            "Updated v%s -> v%s (%d files).\nRestart Enigma2 GUI now to apply?" % (
                                res["current"], res["latest"], res["updated_files"]
                            ),
                            MessageBox.TYPE_YESNO,
                        ),
                    ),
                    lambda exc: (
                        self.refreshList(),
                        self.session.open(MessageBox, "Auto-update failed: %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=12),
                    ),
                )
                if not started:
                    self["footer"].setText("Update already running...")

            self.session.openWithCallback(
                _do_install,
                MessageBox,
                "New version available: v%s (current v%s).\nInstall automatic update now?" % (
                    info["latest"], info["current"]
                ),
                MessageBox.TYPE_YESNO,
            )

        started = self._update_job.start(
            check_for_update,
            _checked,
            lambda exc: (
                self.refreshList(),
                self.session.open(MessageBox, "Could not check for updates: %s\n\nCheck /tmp/mizou_iptv.log" % exc, MessageBox.TYPE_ERROR, timeout=10),
            ),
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
            description="Multi-Bouquet IPTV Converter, PC Web Entry, EPG Pro Mizou1984 & Picons",
            icon="plugin.png",
            where=[PluginDescriptor.WHERE_PLUGINMENU],
            fnc=main,
        ),
        PluginDescriptor(
            where=[PluginDescriptor.WHERE_AUTOSTART],
            fnc=on_autostart,
        ),
    ]
