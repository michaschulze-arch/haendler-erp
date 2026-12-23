#!/usr/bin/env bash
# Einmalige Einrichtung auf einem Ubuntu-/Debian-Server (als root, im Projektordner):
#   bash scripts/einrichten.sh erp.ihre-domain.de "Ihre Firma GmbH"
# Vorher muss die Domain per DNS-A-Eintrag auf diesen Server zeigen.
set -euo pipefail
cd "$(dirname "$0")/.."
DOMAIN="${1:?Aufruf: bash scripts/einrichten.sh <domain> <firmenname>}"
FIRMA="${2:?Firmenname fehlt}"
[[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "Ungültige Domain"; exit 1; }
[[ "$FIRMA" != *[\"\\]* ]] || { echo "Firmenname bitte ohne Anführungszeichen"; exit 1; }
[[ -e config.yaml || -e .env ]] && { echo "config.yaml oder .env gibt es schon – nichts geändert."; exit 1; }

zufall() { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
PASSWORT="$(zufall 12)"
umask 077
echo "DB_PASSWORD=$(zufall 24)" > .env
cat > config.yaml <<YAML
public_url: "https://$DOMAIN"
secret: "$(zufall 32)"          # verschlüsselt die Zugangsdaten – nie ändern
web:
  user: admin
  password: "$PASSWORT"
sync_interval_minutes: 10
invoice_on_label: true       # ein Klick: Label + Rechnung
invoice_auto_deliver: true   # Rechnung sofort an Marktplatz bzw. Kunden
companies:
  - key: firma
    name: "$FIRMA"
YAML
[[ "${NUR_KONFIG:-}" == 1 ]] && exit 0

command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
docker compose up -d --build

if command -v caddy >/dev/null; then
  echo "Caddy ist schon da – bitte selbst eintragen: $DOMAIN { reverse_proxy 127.0.0.1:8000 }"
else
  apt-get update && apt-get install -y caddy
  printf '%s {\n    reverse_proxy 127.0.0.1:8000\n}\n' "$DOMAIN" > /etc/caddy/Caddyfile
  systemctl reload caddy
fi

command -v age >/dev/null || { apt-get update && apt-get install -y age; }
command -v crontab >/dev/null || apt-get install -y cron
( crontab -l 2>/dev/null | grep -v 'scripts/sicherung.sh' || true
  echo "17 * * * * bash '$PWD/scripts/sicherung.sh'" ) | crontab -

echo
echo "Fertig: https://$DOMAIN"
echo "Benutzer: admin   Passwort: $PASSWORT   (jetzt in einen Passwort-Manager übernehmen)"
