#!/bin/bash
# Ruft den Vormonat für alle aktiven Konten ab (wie der monatliche Zeitplan).
cd "$(dirname "$0")"
.venv/bin/python abruf.py 2>&1 | tee letzter-abruf.txt
echo
echo "Fertig. Ergebnisse im Ordner Ablage. Dieses Fenster kann geschlossen werden."
