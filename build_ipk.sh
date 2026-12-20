#!/bin/sh
# Builds an Enigma2 .ipk installer package locally (Linux/macOS)
set -e
VERSION="2.0.1"
PKG_NAME="enigma2-plugin-extensions-mizouiptvbouquet_${VERSION}_all.ipk"
BUILD_DIR="./_ipk_build"

rm -rf "$BUILD_DIR" "$PKG_NAME"
mkdir -p "$BUILD_DIR/CONTROL" "$BUILD_DIR/usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet" "$BUILD_DIR/etc/enigma2"

cp usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet/*.py "$BUILD_DIR/usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet/"
if ls usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet/*.png >/dev/null 2>&1; then
  cp usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet/*.png "$BUILD_DIR/usr/lib/enigma2/python/Plugins/Extensions/MizouIPTVBouquet/"
fi
cp etc/enigma2/mizou_iptv_config.example.json "$BUILD_DIR/etc/enigma2/"
cp CONTROL/control CONTROL/postinst CONTROL/prerm "$BUILD_DIR/CONTROL/"
chmod 755 "$BUILD_DIR/CONTROL/postinst" "$BUILD_DIR/CONTROL/prerm"

echo "2.0" > "$BUILD_DIR/debian-binary"
tar --numeric-owner -czf "$BUILD_DIR/control.tar.gz" -C "$BUILD_DIR/CONTROL" .
tar --numeric-owner -czf "$BUILD_DIR/data.tar.gz" -C "$BUILD_DIR" usr etc
ar rcs "$PKG_NAME" "$BUILD_DIR/debian-binary" "$BUILD_DIR/control.tar.gz" "$BUILD_DIR/data.tar.gz"
rm -rf "$BUILD_DIR"
echo "Built: $PKG_NAME"
