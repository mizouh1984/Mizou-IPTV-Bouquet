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
    picon = cfg.get("picons", {})
    sched = cfg.get("schedule", {})

    rows = []
    for s in sources:
        mode_lbl = "Xtream Codes" if s.get("mode") == "xtream" else "رابط M3U"
        detail = _esc(s.get("server") or s.get("m3u_url") or "")
        user = _esc(s.get("username") or "-")
        sid = _esc(s.get("id") or "")
        sname = _esc(s.get("name") or sid)
        cnt = _esc(s.get("channel_count") or 0)
        upd = _esc(s.get("last_updated") or "لم يتم التحديث")
        rows.append(
            '<tr><td><strong>%s</strong><div class="sub">%s · %s قناة · %s</div></td>'
            '<td dir="ltr" class="mono">%s</td><td dir="ltr" class="mono">%s</td>'
            '<td class="actions">'
            '<form method="post" action="/update" style="display:inline">'
            '<input type="hidden" name="id" value="%s"><button class="btn-sm" style="background:#166534;border-color:#22c55e66">تحميل القنوات</button></form> '
            '<form method="post" action="/delete" style="display:inline">'
            '<input type="hidden" name="id" value="%s"><button class="btn-sm btn-del">حذف</button></form>'
            '</td></tr>' % (sname, mode_lbl, cnt, upd, detail, user, sid, sid)
        )
    table_body = "".join(rows) if rows else '<tr><td colspan="4" class="empty">لا توجد باقات مضافة بعد — أضف أول سيرفر من النموذج أدناه.</td></tr>'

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
.wrap{max-width:980px;margin:0 auto;padding:24px 16px}
h1{font-size:22px;margin:0 0 6px}h2{font-size:16px;margin:0 0 14px;color:#fff}
.sub{color:#8ea3b8;font-size:12px}
.card{background:#121a23;border:1px solid #212d3b;border-radius:8px;padding:18px;margin-top:16px}
label{display:block;font-size:13px;color:#cbd5e1;margin:10px 0 4px}
input,select{width:100%%;box-sizing:border-box;padding:10px 12px;border-radius:6px;border:1px solid #243242;background:#0b1117;color:#fff;font-size:14px}
.mono{font-family:ui-monospace,monospace;font-size:12px}
.btn{margin-top:14px;padding:10px 18px;border:0;border-radius:6px;background:#0ea5e9;color:#06131d;font-weight:600;cursor:pointer;font-size:14px}
.btn-sm{padding:6px 10px;border:1px solid #2b3b4e;border-radius:5px;background:#1a2533;color:#fff;cursor:pointer;font-size:12px}
.btn-del{border-color:#7f1d1d;color:#fca5a5;background:#2a1215}
table{width:100%%;border-collapse:collapse;font-size:13px}
th,td{padding:10px 8px;border-bottom:1px solid #212d3b;text-align:right}
.empty{text-align:center;color:#7d91a6;padding:20px}
.msg{padding:10px 14px;border-radius:6px;margin-top:14px;font-size:13px}
.msg.ok{background:#14532d55;border:1px solid #22c55e66;color:#86efac}
.msg.err{background:#7f1d1d55;border:1px solid #ef444466;color:#fca5a5}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:640px){.grid{grid-template-columns:1fr}}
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
<h1>Mizou IPTV Bouquet <span class="sub mono">v2.0.2</span></h1>
<div class="sub">واجهة إدخال السيرفرات والباقات من الكمبيوتر · مرتبطة بـ EPG Pro Mizou1984 وتحميل الشعارات تلقائياً</div>
</div>
<form method="post" action="/self-update">
<button class="btn" style="margin-top:0;background:#16a34a;color:#fff" type="submit">تحديث تلقائي للبلوقن</button>
</form>
</div>
%s
<div class="card">
<div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:10px">
<h2 style="margin:0">الباقات المضافة حالياً</h2>
<form method="post" action="/update" style="margin:0">
<input type="hidden" name="id" value="">
<button class="btn-sm" style="background:#0369a1;border-color:#38bdf866;padding:7px 14px" type="submit">تحميل كل القنوات الآن</button>
</form>
</div>
<table><thead><tr><th>الباقة</th><th>السيرفر / الرابط</th><th>المستخدم</th><th>إجراء</th></tr></thead>
<tbody>%s</tbody></table>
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
<label><input type="checkbox" name="update_now" value="1" checked style="width:auto"> تحميل القنوات وربط EPG Pro Mizou1984 والشعارات فوراً</label>
<div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:14px">
<button class="btn" style="margin-top:0;background:#16a34a;color:#fff" type="submit" name="update_now" value="1">حفظ وتحميل القنوات</button>
<button class="btn" style="margin-top:0" type="submit" name="save_only" value="1">حفظ فقط</button>
</div>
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
        table_body,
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
                    "server": server,
                    "username": (form.get("username") or "").strip(),
                    "password": form.get("password") or "",
                    "output": "m3u8" if form.get("output") == "m3u8" else "ts",
                    "m3u_url": m3u_url,
                })
                msg = "تم حفظ الباقة: %s" % name
                if form.get("save_only") != "1" and form.get("update_now") == "1":
                    res = run_update(entry["id"])
                    msg += " (تم تحميل %d قناة وربط EPG Pro Mizou1984 والشعارات في الخلفية)" % res["channels"]
                self._send_html(_render_page(message=msg))
                return

            if self.path == "/update":
                sid = (form.get("id") or "").strip()
                res = run_update(sid or None)
                self._send_html(_render_page(message="تم تحديث %d قناة بنجاح." % res["channels"]))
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
