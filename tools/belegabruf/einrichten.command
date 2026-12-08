#!/bin/bash
# Einrichtung für macOS: Doppelklick im Finder (oder im Terminal: ./einrichten.command)
# - legt eine eigene Python-Umgebung im Skriptordner an
# - installiert die benötigten Pakete
# - richtet den monatlichen Start (3. des Monats, 9:00 Uhr) über launchd ein
set -e
cd "$(dirname "$0")"
ORDNER="$(pwd)"
LABEL="local.haendler-erp.belegabruf"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

echo "== Buchhaltungs-Abruf einrichten in: $ORDNER"

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c "import sys; assert sys.version_info >= (3,10)" 2>/dev/null; then
  echo "Python 3.10+ fehlt. Bitte von https://www.python.org/downloads/macos/ installieren und danach erneut starten."
  read -n 1 -s -r -p "Taste drücken zum Schließen …"; exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "== Lege Python-Umgebung an …"
  python3 -m venv .venv
fi
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
echo "== Pakete installiert."

if [ ! -f config.yaml ]; then
  cp config.beispiel.yaml config.yaml
  chmod 600 config.yaml
  echo "== config.yaml angelegt – bitte Zugangsdaten und ausgabe_ordner eintragen."
fi

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ORDNER/.venv/bin/python</string>
    <string>$ORDNER/abruf.py</string>
  </array>
  <key>WorkingDirectory</key><string>$ORDNER</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Day</key><integer>3</integer>
    <key>Hour</key><integer>9</integer>
    <key>Minute</key><integer>0</integer>
  </dict>
  <key>StandardOutPath</key><string>$ORDNER/launchd.log</string>
  <key>StandardErrorPath</key><string>$ORDNER/launchd.log</string>
</dict>
</plist>
EOF
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "== Monatlicher Start eingerichtet: jeden 3. um 9:00 Uhr."
echo "   Schläft der Mac um diese Zeit, läuft der Abruf beim Aufwachen."
echo
echo "Nächste Schritte:"
echo "  1. config.yaml ausfüllen (öffnen mit: open -e \"$ORDNER/config.yaml\")"
echo "  2. Test:        cd \"$ORDNER\" && .venv/bin/python abruf.py --test"
echo "  3. Probelauf:   cd \"$ORDNER\" && .venv/bin/python abruf.py --monat 2026-11"
echo "  Sofort per Zeitplan auslösen: launchctl kickstart gui/$(id -u)/$LABEL"
echo
read -n 1 -s -r -p "Fertig – Taste drücken zum Schließen …"
