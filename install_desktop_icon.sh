#!/usr/bin/env bash
set -e

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
APPS_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
DESKTOP_FILE="$APPS_DIR/slicut.desktop"

mkdir -p "$APPS_DIR" "$ICON_DIR"

if [ -f "$APP_DIR/assets/logo.png" ]; then
    cp -f "$APP_DIR/assets/logo.png" "$ICON_DIR/slicut.png"
    ICON_VALUE="$ICON_DIR/slicut.png"
else
    ICON_VALUE="video-x-generic"
fi

chmod +x "$APP_DIR/run.sh"

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=SliCut
GenericName=Video Editor
Comment=Fast Offline Linux Video Editor (PySide6, libmpv, FFmpeg)
Exec="$APP_DIR/run.sh" %f
Path=$APP_DIR
Icon=$ICON_VALUE
Terminal=false
Categories=AudioVideo;Video;AudioVideoEditing;
MimeType=application/json;
StartupNotify=true
StartupWMClass=main.py
EOF

chmod +x "$DESKTOP_FILE"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi
if command -v kbuildsycoca6 >/dev/null 2>&1; then
    kbuildsycoca6 >/dev/null 2>&1 || true
elif command -v kbuildsycoca5 >/dev/null 2>&1; then
    kbuildsycoca5 >/dev/null 2>&1 || true
fi

echo "[SliCut] Installed Application Launcher entry:"
echo "  $DESKTOP_FILE"
echo "[SliCut] You can now search for 'SliCut' in your KDE Application Launcher and pin it to your taskbar."
