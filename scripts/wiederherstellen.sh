#!/usr/bin/env bash
# Spielt eine Sicherung in eine LEERE Installation ein (frischer Ordner aus GitHub).
#   bash scripts/wiederherstellen.sh erp-2027-01-05_0217-tag.tar.gz.age erp-schluessel.txt
# Die Software wird danach absichtlich noch nicht gestartet.
set -euo pipefail
DATEI="$(realpath "${1:?Sicherungsdatei fehlt}")"
SCHLUESSEL="${2:-}"
[[ -z "$SCHLUESSEL" ]] || SCHLUESSEL="$(realpath "$SCHLUESSEL")"
cd "$(dirname "$0")/.."
umask 077
if [[ -e config.yaml || -e .env || -n "$(ls -A data 2>/dev/null)" ]]; then
  echo "Hier gibt es schon eine Installation – abgebrochen, nichts geändert."; exit 1
fi
TMP="$(mktemp -d .wieder.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT
if [[ "$DATEI" == *.age ]]; then
  [[ -n "$SCHLUESSEL" ]] || { echo "Schlüsseldatei fehlt"; exit 1; }
  age -d -i "$SCHLUESSEL" "$DATEI" > "$TMP/sicherung.tar.gz"
else
  cp "$DATEI" "$TMP/sicherung.tar.gz"
fi
mkdir "$TMP/inhalt"
# nur diese vier Einträge – eine manipulierte Sicherung kann so keine Programmdateien ersetzen
tar xzf "$TMP/sicherung.tar.gz" -C "$TMP/inhalt" db.sql.gz data config.yaml .env
rm -rf data
mv "$TMP/inhalt/data" "$TMP/inhalt/config.yaml" "$TMP/inhalt/.env" .
docker compose up -d db
for _ in $(seq 60); do docker compose exec -T db pg_isready -U erp -d erp >/dev/null 2>&1 && break; sleep 2; done
sleep 5   # beim allerersten Start startet Postgres einmal neu
gunzip -c "$TMP/inhalt/db.sql.gz" | docker compose exec -T db psql -q -v ON_ERROR_STOP=1 -U erp erp >/dev/null
cat <<'HINWEIS'
Daten sind eingespielt. VOR dem Start:
 1. Alten Server ausschalten oder vom Netz nehmen – sonst melden zwei Systeme an die Marktplätze.
 2. Nach einem Angriff: Programm aktualisieren und alle Schlüssel/Passwörter (Marktplätze, DHL, PayPal,
    Anmeldung) neu erzeugen; die alten gelten als bekannt.
 3. Letzte Rechnungsnummer prüfen: Was nach der Sicherung entstand, fehlt hier.
Dann: docker compose up -d --build   (Domain auf diesen Server zeigen lassen)
HINWEIS
