#!/usr/bin/env bash
# Tägliche Sicherung: Datenbank, Belege und Konfiguration nach ./sicherung (14 Tage).
# Die Dateien enthalten Kundendaten und Schlüssel – zusätzlich verschlüsselt außerhalb des Servers ablegen.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p sicherung
TAG="$(date +%F)"
docker compose exec -T db pg_dump -U erp erp | gzip > "sicherung/db-$TAG.sql.gz.tmp"
mv "sicherung/db-$TAG.sql.gz.tmp" "sicherung/db-$TAG.sql.gz"
tar czf "sicherung/dateien-$TAG.tar.gz" data config.yaml .env
find sicherung -type f -mtime +14 -delete
