#!/usr/bin/env bash
# Ein Update für alle Firmen auf diesem Server. Jede liegt in einem eigenen Ordner, z. B. /opt/erp/firma1.
#   bash scripts/alle-aktualisieren.sh /opt/erp
# Je Firma: erst sichern, dann neuen Stand holen und neu starten. Beim ersten Fehler wird abgebrochen.
set -euo pipefail
BASIS="${1:?Ordner mit den Firmen fehlt, z. B. /opt/erp}"
for dir in "$BASIS"/*/; do
  [[ -f "$dir/docker-compose.yml" && -f "$dir/.env" ]] || continue
  echo "== $dir"
  bash "$dir/scripts/sicherung.sh"
  git -C "$dir" pull --ff-only
  (cd "$dir" && docker compose up -d --build)
done
echo "Alle Firmen sind aktuell."
