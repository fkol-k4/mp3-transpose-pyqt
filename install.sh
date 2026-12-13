#!/bin/sh
# Installs MP3 Transposer for the current user (Debian 13 Trixie).
set -e
cd "$(dirname "$0")"

echo "Installing required Debian packages (needs sudo)..."
sudo apt install -y python3-pyqt6 ffmpeg rubberband-cli

mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"

# Remove an older install that used the name "mp3-transposer"
rm -f "$HOME/.local/bin/mp3-transposer" \
      "$HOME/.local/share/applications/mp3-transposer.desktop"

install -m 755 mp3transpose-pyqt.py "$HOME/.local/bin/mp3transpose-pyqt"

cat > "$HOME/.local/share/applications/mp3transpose-pyqt.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=MP3 Transposer
Comment=Bulk pitch-shift MP3 files by semitones
Exec=$HOME/.local/bin/mp3transpose-pyqt %F
Icon=audio-x-generic
Terminal=false
Categories=AudioVideo;Audio;
MimeType=audio/mpeg;
EOF

update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
echo "Done. Start it from your applications menu (MP3 Transposer)"
echo "or run: ~/.local/bin/mp3transpose-pyqt"
