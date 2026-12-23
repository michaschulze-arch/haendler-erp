#!/usr/bin/env bash
# Stündliche Sicherung von Datenbank, Belegen und Konfiguration nach ./sicherung.
# Liegt in sicherung-schluessel.pub ein age-Empfänger („age1…“), wird verschlüsselt: Der Server kann dann
# Sicherungen schreiben, aber nicht lesen. Stundenstände bleiben 2 Tage, Tagesstände („-tag“) 30 Tage.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p sicherung data
TMP="$(mktemp -d sicherung/.tmp.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT
NAME="erp-$(date +%F_%H%M)"
ls sicherung/erp-"$(date +%F)"_*-tag.* >/dev/null 2>&1 || NAME="$NAME-tag"   # erste Sicherung des Tages
docker compose exec -T db pg_dump -U erp erp | gzip > "$TMP/db.sql.gz"
FILES=(-C "$TMP" db.sql.gz -C "$PWD" data config.yaml .env)
if [[ -s sicherung-schluessel.pub ]]; then
  tar czf - "${FILES[@]}" | age -R sicherung-schluessel.pub -o "$TMP/out"
  mv "$TMP/out" "sicherung/$NAME.tar.gz.age"
else
  echo "WARNUNG: unverschlüsselt – sicherung-schluessel.pub fehlt (ANLEITUNG, Abschnitt Datensicherung)" >&2
  tar czf "$TMP/out" "${FILES[@]}"
  mv "$TMP/out" "sicherung/$NAME.tar.gz"
fi
date > data/letzte_sicherung   # die Software warnt, wenn das älter als 3 Stunden ist
find sicherung -maxdepth 1 -type f -name 'erp-*' ! -name '*-tag.*' -mmin +2880 -delete
find sicherung -maxdepth 1 -type f -name 'erp-*-tag.*' -mtime +30 -delete
