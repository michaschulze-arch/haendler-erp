#!/usr/bin/env bash
# Läuft auf dem RESERVE-Server: holt die Sicherungen vom Hauptserver ab. Der Hauptserver kennt die Reserve
# nicht und kann dort nichts löschen. Schon Abgeholtes wird nie überschrieben.
#   bash scripts/abholen.sh backup@hauptserver:/opt/haendler-erp/sicherung/ /srv/sicherungen/firma1
set -euo pipefail
QUELLE="${1:?Quelle fehlt (benutzer@server:/pfad/sicherung/)}"
ZIEL="${2:?Zielordner fehlt}"
umask 077
mkdir -p "$ZIEL"
rsync -rt --ignore-existing --include='erp-*' --exclude='*' "$QUELLE" "$ZIEL/"
find "$ZIEL" -maxdepth 1 -type f -name 'erp-*' -mtime +90 -delete
# Alarm, wenn seit 3 Stunden nichts Neues da ist
[[ -n "$(find "$ZIEL" -maxdepth 1 -type f -name 'erp-*' -mmin -180)" ]] || { echo "WARNUNG: keine frische Sicherung in $ZIEL" >&2; exit 2; }
