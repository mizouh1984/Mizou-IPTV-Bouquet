#!/bin/sh
# ==========================================================
# Mizou IPTV Bouquet — Public GitHub Installer for Enigma2
# Repository: https://github.com/mizouh1984/Mizou-IPTV-Bouquet
# ==========================================================
set -e

RAW_BASE="https://raw.githubusercontent.com/mizouh1984/Mizou-IPTV-Bouquet/main"
PLUGIN_DIR="/usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet"
CONF_FILE="/etc/enigma2/mizou_iptv_config.json"

echo "[1/4] Preparing directories..."
mkdir -p "$PLUGIN_DIR" /etc/enigma2/epgpro /usr/share/enigma2/picon

echo "[2/4] Downloading plugin files & icon from GitHub (v2.1.1)..."
TS="$(date +%s)"
for f in __init__.py plugin.py converter.py epg_bridge.py picon_downloader.py smart_tools.py web_server.py updater.py plugin.png plugin_fhd.png; do
  if wget -q --no-check-certificate "$RAW_BASE/usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet/$f?t=$TS" -O "$PLUGIN_DIR/$f.tmp" && [ -s "$PLUGIN_DIR/$f.tmp" ]; then
    mv -f "$PLUGIN_DIR/$f.tmp" "$PLUGIN_DIR/$f"
    rm -f "$PLUGIN_DIR/${f%.py}.pyc" "$PLUGIN_DIR/${f%.py}.pyo" 2>/dev/null || true
  else
    rm -f "$PLUGIN_DIR/$f.tmp" 2>/dev/null || true
    echo "  ! Warning: could not download $f"
  fi
done
rm -rf "$PLUGIN_DIR/__pycache__" 2>/dev/null || true

if [ ! -f "$CONF_FILE" ]; then
  echo "[3/4] Creating default configuration..."
  wget -q --no-check-certificate "$RAW_BASE/etc/enigma2/mizou_iptv_config.example.json" -O "$CONF_FILE"
  chmod 600 "$CONF_FILE" 2>/dev/null || true
else
  echo "[3/4] Keeping existing user configuration ($CONF_FILE)."
fi

echo "[4/4] Finished! Restart Enigma2 GUI (init 4 && init 3) to load Mizou IPTV Bouquet."
echo "Then open Plugins -> Mizou IPTV Bouquet:"
echo "  - Green: Add Server / Playlist"
echo "  - Blue : PC Web Entry (http://<BOX_IP>:8099)"
echo "  - MENU : Settings (Stream Engine, Cron, EPG Pro Mizou1984, Picons)"
