# -*- coding: utf-8 -*-
"""
Embedded PC Web Configuration Server for Mizou IPTV Bouquet.
Open http://<ENIGMA2_IP>:8099 from any PC or phone on your LAN
to enter Host / Server URL, Username, Password, or M3U URL using a keyboard.
Python 2/3 standard library only — zero external dependencies.
"""
from __future__ import print_function
import socket
import threading

try:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn
    from urllib.parse import parse_qs
    import html as _html
    def _esc(val):
        return _html.escape("" if val is None else str(val), quote=True)
except ImportError:
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer
    from SocketServer import ThreadingMixIn
    from urlparse import parse_qs
    import cgi
    def _esc(val):
        return cgi.escape("" if val is None else str(val), quote=True)

from .converter import (
    load_config,
    save_config,
    get_sources,
    upsert_source,
    delete_source,
    run_update,
    rebuild_smart_bouquets,
    sync_epg_now,
    get_last_epg_status,
    sync_cron_job,
    _slugify,
)
from .updater import check_for_update, apply_update, get_current_version

_SERVER = None
_THREAD = None
_PORT = 8099


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _render_page(message="", error=""):
    cfg = load_config()
    sources = get_sources(cfg)
    bq = cfg.get("bouquet", {})
    epg = cfg.get("epg_pro_mizou1984", {})
    tr = cfg.get("epg_translator_ai", {})
    cln = cfg.get("stream_cleaner", {})
    fav = cfg.get("smart_favorites", {})
    picon = cfg.get("picons", {})
    sched = cfg.get("schedule", {})

    cards = []
    for s in sources:
        is_xt = s.get("mode") == "xtream"
        mode_lbl = "XTREAM" if is_xt else "M3U"
        badge_cls = "badge-xt" if is_xt else "badge-m3u"
        raw_detail = str(s.get("server") or s.get("m3u_url") or "")
        safe_host = raw_detail.split("?")[0][:64]
        user = _esc(s.get("username") or "-")
        sid = _esc(s.get("id") or "")
        sname = _esc(s.get("name") or sid)
        cnt_num = int(s.get("channel_count") or 0)
        cnt = _esc(cnt_num)
        role_lbl = "احتياطي" if s.get("role") == "backup" else "أساسي"
        role_cls = "badge-bkp" if s.get("role") == "backup" else "badge-pri"
        upd = _esc(s.get("last_updated") or "لم يتم التحديث")
        dot_cls = "dot-ok" if cnt_num > 0 else "dot-idle"
        ch_cls = "ch-ok" if cnt_num > 0 else "ch-zero"
        cards.append(
            '<div class="srv-card %s">'
            '<div class="srv-main">'
            '<div class="srv-title"><span class="dot %s"></span><strong>%s</strong><span class="badge %s">%s</span><span class="badge %s">%s</span></div>'
            '<div class="srv-meta" dir="ltr">%s%s</div>'
            '</div>'
            '<div class="srv-stats">'
            '<div class="ch-num %s">%s CH</div>'
            '<div class="sub">%s</div>'
            '</div>'
            '<div class="srv-actions">'
            '<form method="post" action="/update" style="display:inline">'
            '<input type="hidden" name="id" value="%s"><button class="btn-sm btn-load">تحميل القنوات</button></form> '
            '<form method="post" action="/delete" style="display:inline">'
            '<input type="hidden" name="id" value="%s"><button class="btn-sm btn-del">حذف</button></form>'
            '</div>'
            '</div>' % (
                "card-ok" if cnt_num > 0 else "card-idle",
                dot_cls, sname, badge_cls, mode_lbl, role_cls, role_lbl,
                _esc(safe_host),
                (" · " + user) if is_xt and s.get("username") else "",
                ch_cls, cnt, upd, sid, sid,
            )
        )
    cards_html = "".join(cards) if cards else '<div class="empty">لا توجد سيرفرات مضافة بعد — أضف أول سيرفر أو قائمة من النموذج أدناه.</div>'

    notice_html = ""
    if message:
        notice_html = '<div class="msg ok">%s</div>' % _esc(message)
    elif error:
        notice_html = '<div class="msg err">%s</div>' % _esc(error)

    return """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Mizou IPTV Bouquet — إدخال البيانات من الكمبيوتر</title>
<style>
body{margin:0;font-family:system-ui,-apple-system,Segoe UI,Tahoma,sans-serif;background:#0b1117;color:#e6edf3;line-height:1.5}
.wrap{max-width:1020px;margin:0 auto;padding:24px 16px}
h1{font-size:22px;margin:0 0 6px}h2{font-size:16px;margin:0 0 14px;color:#fff}
.sub{color:#8ea3b8;font-size:12px}
.card{background:#121a23;border:1px solid #212d3b;border-radius:10px;padding:18px;margin-top:16px}
label{display:block;font-size:13px;color:#cbd5e1;margin:10px 0 4px}
input,select{width:100%%;box-sizing:border-box;padding:10px 12px;border-radius:6px;border:1px solid #243242;background:#0b1117;color:#fff;font-size:14px}
.mono{font-family:ui-monospace,monospace;font-size:12px}
.btn{margin-top:14px;padding:10px 18px;border:0;border-radius:6px;background:#0ea5e9;color:#06131d;font-weight:600;cursor:pointer;font-size:14px}
.btn-sm{padding:7px 12px;border:1px solid #2b3b4e;border-radius:6px;background:#1a2533;color:#fff;cursor:pointer;font-size:12px;font-weight:600}
.btn-load{background:#166534;border-color:#22c55e66}
.btn-del{border-color:#7f1d1d;color:#fca5a5;background:#2a1215}
.srv-list{display:flex;flex-direction:column;gap:10px}
.srv-card{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding:14px 16px;border-radius:8px;background:#0d1520;border:1px solid #223041;border-right:4px solid #f59e0b}
.srv-card.card-ok{border-right-color:#22c55e}
.srv-main{flex:1;min-width:220px}
.srv-title{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:15px;color:#fff}
.srv-meta{font-family:ui-monospace,monospace;font-size:12px;color:#8ea3b8;margin-top:4px;text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:460px}
.dot{width:8px;height:8px;border-radius:50%%;display:inline-block}
.dot-ok{background:#22c55e}.dot-idle{background:#f59e0b}
.badge{font-size:10px;font-weight:700;padding:2px 7px;border-radius:4px;letter-spacing:.4px}
.badge-xt{background:#0284c733;color:#7dd3fc;border:1px solid #0284c766}
.badge-m3u{background:#0f766e33;color:#5eead4;border:1px solid #0f766e66}
.badge-pri{background:#14532d66;color:#86efac;border:1px solid #22c55e55}
.badge-bkp{background:#78350f66;color:#fcd34d;border:1px solid #f59e0b55}
.srv-stats{min-width:130px;text-align:left}
.ch-num{font-family:ui-monospace,monospace;font-size:14px;font-weight:700}
.ch-ok{color:#4ade80}.ch-zero{color:#fbbf24}
.srv-actions{display:flex;align-items:center;gap:6px;flex-shrink:0}
.empty{text-align:center;color:#7d91a6;padding:24px}
.msg{padding:10px 14px;border-radius:6px;margin-top:14px;font-size:13px}
.msg.ok{background:#14532d55;border:1px solid #22c55e66;color:#86efac}
.msg.err{background:#7f1d1d55;border:1px solid #ef444466;color:#fca5a5}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:640px){.grid{grid-template-columns:1fr}.srv-stats{text-align:right}}
</style>
<script>
function toggleMode(v){
  document.getElementById('xt_box').style.display = v === 'xtream' ? 'block' : 'none';
  document.getElementById('m3u_box').style.display = v === 'm3u_url' ? 'block' : 'none';
}
</script>
</head>
<body><div class="wrap">
<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px">
<div>
<h1>Mizou IPTV Bouquet <span class="sub mono">v2.1.2</span></h1>
<div class="sub">واجهة إدارة السيرفرات والباقات من الكمبيوتر · مرتبطة بـ EPG Pro Mizou1984 وتحميل الشعارات تلقائياً</div>
</div>
<form method="post" action="/self-update">
<button class="btn" style="margin-top:0;background:#16a34a;color:#fff" type="submit">تحديث تلقائي للبلوقن</button>
</form>
</div>
%s
<div class="card">
<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:14px">
<h2 style="margin:0">السيرفرات والباقات المضافة (%d)</h2>
<form method="post" action="/update" style="margin:0">
<input type="hidden" name="id" value="">
<button class="btn-sm" style="background:#0369a1;border-color:#38bdf866;padding:7px 14px" type="submit">تحميل كل القنوات الآن</button>
</form>
</div>
<div class="srv-list">%s</div>
</div>

<div class="card">
<h2>إضافة سيرفر أو قائمة جديدة</h2>
<form method="post" action="/add">
<label>اسم الباقة في قائمة القنوات</label>
<input type="text" name="name" placeholder="مثال: IPTV Sports" required>
<label>نوع المصدر</label>
<select name="mode" onchange="toggleMode(this.value)">
<option value="xtream">Xtream Codes (سيرفر + مستخدم + كلمة مرور)</option>
<option value="m3u_url">رابط M3U / M3U8 مباشر</option>
</select>
<div id="xt_box">
<label>رابط السيرفر والهوست (Server / Host)</label>
<input type="text" dir="ltr" class="mono" name="server" placeholder="http://example.com:8080">
<label>اسم المستخدم (Username)</label>
<input type="text" dir="ltr" class="mono" name="username" placeholder="username">
<label>كلمة المرور (Password)</label>
<input type="password" dir="ltr" class="mono" name="password" placeholder="password">
<label>صيغة البث</label>
<select name="output"><option value="ts">MPEG-TS (.ts)</option><option value="m3u8">HLS (.m3u8)</option></select>
</div>
<div id="m3u_box" style="display:none">
<label>رابط قائمة M3U</label>
<input type="text" dir="ltr" class="mono" name="m3u_url" placeholder="https://example.com/playlist.m3u">
</div>
<label>دور السيرفر في الباقة الموحّدة الذكية</label>
<select name="role">
<option value="primary">أساسي (Primary — الأولوية الأولى)</option>
<option value="backup">احتياطي (Backup — يُستخدم تلقائياً عند تعطل الأساسي)</option>
</select>
<label><input type="checkbox" name="update_now" value="1" checked style="width:auto"> تحميل القنوات وربط EPG Pro Mizou1984 وSQLite المشترك والشعارات فوراً</label>
<div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:14px">
<button class="btn" style="margin-top:0;background:#16a34a;color:#fff" type="submit" name="update_now" value="1">حفظ وتحميل القنوات</button>
<button class="btn" style="margin-top:0" type="submit" name="save_only" value="1">حفظ فقط</button>
</div>
</form>
</div>

<div class="card">
<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px">
<h2 style="margin:0">الخصائص الذكية وربط SQLite المشترك</h2>
<div style="display:flex;flex-wrap:wrap;gap:8px">
<form method="post" action="/epg-sync" style="margin:0">
<button class="btn-sm" style="background:#059669;border-color:#34d39966;padding:7px 14px" type="submit">مزامنة EPG الآن (eEPGCache)</button>
</form>
<form method="post" action="/smart-rebuild" style="margin:0">
<button class="btn-sm" style="background:#0369a1;border-color:#38bdf866;padding:7px 14px" type="submit">إعادة بناء الباقة الموحّدة والمفضلة الذكية الآن</button>
</form>
</div>
</div>
<div class="sub">ربط تلقائي مع <strong>EPG Pro Mizou1984</strong> و<strong>EPG Translator AI mizou1984</strong>، استيراد مباشر للدليل إلى <code>eEPGCache</code>، مع مُصحّح الروابط الميتة، الباقة الموحّدة الذكية، والمفضلة بالكلمات المفتاحية.</div>
<form method="post" action="/smart-settings">
<div class="grid" style="margin-top:10px">
<div><label>قاعدة بيانات SQLite المشتركة (EPG Pro + Translator AI)</label>
<input type="text" dir="ltr" class="mono" name="shared_sqlite_path" value="%s"></div>
<div><label>كلمات المفضلة الذكية (مفصولة بفاصلة)</label>
<input type="text" dir="ltr" class="mono" name="fav_keywords" value="%s" placeholder="beIN, MBC, SSC, Canal+"></div>
<div><label>فحص وتنظيف الروابط الميتة</label>
<select name="probe_mode">
<option value="sample" %s>عينة سريعة (موصى به)</option>
<option value="full" %s>فحص شامل (أبطأ)</option>
<option value="off" %s>إيقاف الفحص</option>
</select></div>
<div><label>اسم باقة المفضلة الذكية</label>
<input type="text" name="fav_name" value="%s"></div>
</div>
<div style="display:flex;flex-wrap:wrap;gap:18px;margin-top:12px">
<label style="margin:0"><input type="checkbox" name="shared_sqlite_enabled" value="1" %s style="width:auto"> تفعيل قاعدة SQLite المشتركة</label>
<label style="margin:0"><input type="checkbox" name="translator_enabled" value="1" %s style="width:auto"> ربط EPG Translator AI mizou1984</label>
<label style="margin:0"><input type="checkbox" name="unified_enabled" value="1" %s style="width:auto"> الباقة الموحّدة الذكية (Primary/Backup)</label>
<label style="margin:0"><input type="checkbox" name="fav_enabled" value="1" %s style="width:auto"> استخراج المفضلة الذكية</label>
</div>
<button class="btn" type="submit">حفظ إعدادات الخصائص الذكية</button>
</form>
</div>

<div class="card">
<h2>إعدادات البلوقن (مكافئة لزر MENU)</h2>
<form method="post" action="/settings">
<div class="grid">
<div><label>مشغل البث (Stream Type)</label>
<select name="stream_type">
<option value="4097" %s>4097 — GStreamer</option>
<option value="5002" %s>5002 — Exteplayer3</option>
<option value="5001" %s>5001 — GSTPlayer</option>
<option value="1" %s>1 — DVB</option>
</select></div>
<div><label>معدل التحديث الدوري</label>
<select name="interval">
<option value="6h" %s>كل 6 ساعات</option>
<option value="12h" %s>كل 12 ساعة</option>
<option value="24h" %s>يومياً</option>
<option value="weekly" %s>أسبوعياً</option>
</select></div>
<div><label>مسار EPG Pro Mizou1984</label>
<input type="text" dir="ltr" class="mono" name="epg_data_dir" value="%s"></div>
<div><label>مسار شعارات القنوات (Picons)</label>
<input type="text" dir="ltr" class="mono" name="picon_path" value="%s"></div>
</div>
<button class="btn" type="submit">حفظ الإعدادات</button>
</form>
</div>
</div></body></html>""" % (
        notice_html,
        len(sources),
        cards_html,
        _esc(epg.get("shared_sqlite_path") or "/etc/enigma2/epgpro/mizou_epg_bridge.db"),
        _esc(fav.get("keywords") or "beIN, MBC, SSC, Canal+"),
        "selected" if cln.get("probe_mode", "sample") == "sample" else "",
        "selected" if cln.get("probe_mode") == "full" else "",
        "selected" if cln.get("probe_mode") == "off" else "",
        _esc(fav.get("bouquet_name") or "Mizou Smart Favorites"),
        "checked" if epg.get("shared_sqlite_enabled", True) else "",
        "checked" if tr.get("enabled", True) else "",
        "checked" if cln.get("unified_fallback_enabled", True) else "",
        "checked" if fav.get("enabled", True) else "",
        "selected" if str(bq.get("stream_type", "4097")) == "4097" else "",
        "selected" if str(bq.get("stream_type")) == "5002" else "",
        "selected" if str(bq.get("stream_type")) == "5001" else "",
        "selected" if str(bq.get("stream_type")) == "1" else "",
        "selected" if sched.get("interval") == "6h" else "",
        "selected" if sched.get("interval") == "12h" else "",
        "selected" if sched.get("interval", "24h") == "24h" else "",
        "selected" if sched.get("interval") == "weekly" else "",
        _esc(epg.get("data_dir") or "/etc/enigma2/epgpro"),
        _esc(picon.get("target_path") or "/usr/share/enigma2/picon"),
    )


class _ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_html(self, body, code=200):
        raw = body.encode("utf-8") if hasattr(body, "encode") else body
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_form(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 65536:
            return {}
        data = self.rfile.read(length).decode("utf-8", errors="ignore")
        parsed = parse_qs(data)
        return dict((k, v[0] if v else "") for k, v in parsed.items())

    def do_GET(self):
        self._send_html(_render_page())

    def do_POST(self):
        form = self._read_form()
        try:
            if self.path == "/add":
                name = (form.get("name") or "").strip()
                mode = "m3u_url" if form.get("mode") == "m3u_url" else "xtream"
                server = (form.get("server") or "").strip()
                m3u_url = (form.get("m3u_url") or "").strip()
                if server and not server.lower().startswith(("http://", "https://")):
                    server = "http://" + server
                if m3u_url and not m3u_url.lower().startswith(("http://", "https://")):
                    m3u_url = "http://" + m3u_url
                if not name:
                    raise ValueError("يرجى إدخال اسم الباقة.")
                if mode == "xtream" and not server:
                    raise ValueError("يرجى إدخال رابط السيرفر أو الهوست.")
                if mode == "m3u_url" and not m3u_url:
                    raise ValueError("يرجى إدخال رابط M3U.")
                entry = upsert_source({
                    "id": "",
                    "name": name,
                    "mode": mode,
                    "role": "backup" if form.get("role") == "backup" else "primary",
                    "server": server,
                    "username": (form.get("username") or "").strip(),
                    "password": form.get("password") or "",
                    "output": "m3u8" if form.get("output") == "m3u8" else "ts",
                    "m3u_url": m3u_url,
                })
                msg = "تم حفظ الباقة: %s" % name
                if form.get("save_only") != "1" and form.get("update_now") == "1":
                    res = run_update(entry["id"])
                    msg += " (تم تحميل %d قناة، استبعاد %d ميت، مفضلة ذكية %d)" % (
                        res["channels"], res.get("dead_removed", 0), res.get("favorites", 0)
                    )
                self._send_html(_render_page(message=msg))
                return

            if self.path == "/smart-settings":
                cfg = load_config()
                cfg.setdefault("epg_pro_mizou1984", {})["shared_sqlite_enabled"] = form.get("shared_sqlite_enabled") == "1"
                cfg["epg_pro_mizou1984"]["shared_sqlite_path"] = (form.get("shared_sqlite_path") or "/etc/enigma2/epgpro/mizou_epg_bridge.db").strip()
                cfg.setdefault("epg_translator_ai", {})["enabled"] = form.get("translator_enabled") == "1"
                cfg["epg_translator_ai"]["auto_trigger_after_update"] = form.get("translator_enabled") == "1"
                mode_val = form.get("probe_mode") or "sample"
                cfg.setdefault("stream_cleaner", {})["probe_mode"] = mode_val if mode_val in ("sample", "full", "off") else "sample"
                cfg["stream_cleaner"]["enabled"] = mode_val != "off"
                cfg["stream_cleaner"]["unified_fallback_enabled"] = form.get("unified_enabled") == "1"
                cfg.setdefault("smart_favorites", {})["enabled"] = form.get("fav_enabled") == "1"
                cfg["smart_favorites"]["bouquet_name"] = (form.get("fav_name") or "Mizou Smart Favorites").strip()
                cfg["smart_favorites"]["keywords"] = (form.get("fav_keywords") or "beIN, MBC, SSC, Canal+").strip()
                save_config(cfg)
                self._send_html(_render_page(message="تم حفظ إعدادات الخصائص الذكية وربط SQLite المشترك."))
                return

            if self.path == "/epg-sync":
                st = sync_epg_now(background=False)
                if st.get("ok"):
                    self._send_html(_render_page(
                        message="تمت مزامنة EPG: %d قناة مطابقة، %d برنامج مستورد، %d أُرسلت إلى eEPGCache." % (
                            st.get("matched_channels", 0), st.get("events", 0), st.get("pushed_to_cache", 0)
                        )
                    ))
                else:
                    self._send_html(_render_page(error="تعذرت مزامنة EPG: %s" % (st.get("error") or "تحقق من رابط XMLTV")))
                return

            if self.path == "/smart-rebuild":
                st = rebuild_smart_bouquets()
                self._send_html(_render_page(
                    message="تم إعادة بناء الباقة الموحّدة (%d قناة، بدائل %d) والمفضلة الذكية (%d قناة) ومزامنة SQLite المشترك." % (
                        st.get("unified", 0), st.get("fallbacks", 0), st.get("favorites", 0)
                    )
                ))
                return

            if self.path == "/update":
                sid = (form.get("id") or "").strip()
                res = run_update(sid or None)
                self._send_html(_render_page(
                    message="تم تحديث %d قناة (استبعاد %d ميت، موحّدة %d، مفضلة ذكية %d)." % (
                        res["channels"], res.get("dead_removed", 0), res.get("unified", 0), res.get("favorites", 0)
                    )
                ))
                return

            if self.path == "/delete":
                sid = (form.get("id") or "").strip()
                delete_source(sid)
                self._send_html(_render_page(message="تم حذف الباقة."))
                return

            if self.path == "/settings":
                cfg = load_config()
                cfg["bouquet"]["stream_type"] = form.get("stream_type") or "4097"
                cfg["schedule"]["interval"] = form.get("interval") or "24h"
                cfg["epg_pro_mizou1984"]["data_dir"] = (form.get("epg_data_dir") or "/etc/enigma2/epgpro").strip()
                cfg["picons"]["target_path"] = (form.get("picon_path") or "/usr/share/enigma2/picon").strip()
                save_config(cfg)
                sync_cron_job(cfg)
                self._send_html(_render_page(message="تم حفظ الإعدادات وتحديث جدول التحديث الدوري."))
                return

            if self.path == "/self-update":
                info = check_for_update()
                if not info.get("has_update"):
                    self._send_html(_render_page(message="البلوقن محدث بالفعل إلى آخر إصدار (v%s)." % info.get("current", get_current_version())))
                    return
                res = apply_update()
                self._send_html(_render_page(message="تم التحديث التلقائي من v%s إلى v%s (%d ملف). أعد تشغيل واجهة Enigma2 لتفعيل التحديث." % (res["current"], res["latest"], res["updated_files"])))
                return

            self._send_html(_render_page(error="مسار غير معروف."), 404)
        except Exception as exc:
            self._send_html(_render_page(error=str(exc)), 400)


def start_web_server(port=None):
    global _SERVER, _THREAD, _PORT
    if _SERVER is not None:
        return "http://%s:%d" % (get_local_ip(), _PORT)
    cfg = load_config()
    _PORT = int(port or cfg.get("web_server", {}).get("port") or 8099)
    _SERVER = _ThreadedHTTPServer(("0.0.0.0", _PORT), _Handler)
    _THREAD = threading.Thread(target=_SERVER.serve_forever)
    _THREAD.daemon = True
    _THREAD.start()
    return "http://%s:%d" % (get_local_ip(), _PORT)


def stop_web_server():
    global _SERVER, _THREAD
    if _SERVER is not None:
        try:
            _SERVER.shutdown()
            _SERVER.server_close()
        except Exception:
            pass
        _SERVER = None
        _THREAD = None


def get_web_server_url():
    if _SERVER is None:
        return None
    return "http://%s:%d" % (get_local_ip(), _PORT)
