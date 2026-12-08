#!/bin/bash
# Zeigt, welche Berechtigungen die App "Buchhaltung" in jedem Shopify-Shop wirklich hat.
cd "$(dirname "$0")"
.venv/bin/python - <<'PY' 2>&1 | tee shopify-berechtigungen.txt
import yaml
from quellen.shopify import Shop
cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
for f in cfg["firmen"]:
    for k in f.get("shopify") or []:
        if k.get("aktiv", True) is False: continue
        try:
            d = Shop(k).gql("{currentAppInstallation{accessScopes{handle}}}", {})
            print(k["name"], ":", ", ".join(sorted(s["handle"] for s in d["currentAppInstallation"]["accessScopes"])))
        except Exception as e:
            print(k["name"], ": FEHLER", str(e)[:200])
PY
echo; echo "Fertig. Dieses Fenster kann geschlossen werden."
