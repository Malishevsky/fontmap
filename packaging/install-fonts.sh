#!/usr/bin/env bash
# Установка шрифтов fontmap без apt: то же, что делает deb-пакет fontmap-fonts.
#   ./install-fonts.sh              — в /usr/share/fonts/truetype/fontmap (нужен root)
#   ./install-fonts.sh /opt/fonts   — в свою папку; модулю тогда передайте её: FontMap.load(fonts="/opt/fonts")
set -euo pipefail
cd "$(dirname "$0")"
TARGET="${1:-/usr/share/fonts/truetype/fontmap}"
mkdir -p "$TARGET"
cp -f fonts/* "$TARGET"/
if [ "$TARGET" = "/usr/share/fonts/truetype/fontmap" ]; then
    mkdir -p /usr/share/fontmap /var/cache/fontmap
    cp -f fonts/fontmap-fonts.json /usr/share/fontmap/
    cat > /usr/share/fontmap/fonts.conf <<CONF
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <dir>$TARGET</dir>
  <cachedir>/var/cache/fontmap</cachedir>
</fontconfig>
CONF
    FONTCONFIG_FILE=/usr/share/fontmap/fonts.conf fc-cache -f >/dev/null 2>&1 || true
fi
fc-cache -f "$TARGET" >/dev/null 2>&1 || true
if command -v coolconfig >/dev/null 2>&1; then
    coolconfig update-system-template || echo "не удалось обновить шаблон Collabora: coolconfig update-system-template" >&2
fi
echo "шрифты fontmap установлены в $TARGET ($(ls "$TARGET" | wc -l) файлов)"
