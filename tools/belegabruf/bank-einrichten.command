#!/bin/bash
# Einmalige Einrichtung des Bankabrufs:
# 1. legt die Online-Banking-PIN im macOS-Schlüsselbund ab (Eingabe hier, unsichtbar – nicht in config.yaml)
# 2. wählt das TAN-Verfahren (SecureGo plus) und holt die erste Freigabe
cd "$(dirname "$0")"
echo "== Bankabruf einrichten"
echo
.venv/bin/python - <<'PY'
import yaml
for f in yaml.safe_load(open("config.yaml", encoding="utf-8"))["firmen"]:
    for k in f.get("bank") or []:
        print(f"  {f['name']}: {k['name']}  (Anmeldename {k['benutzer']})")
PY
echo
read -p "Anmeldename (VR-NetKey/Alias) des Kontos, das eingerichtet werden soll: " BENUTZER
echo
echo "Jetzt zweimal die Online-Banking-PIN eingeben (die Eingabe ist unsichtbar):"
security add-generic-password -U -s "Buchhaltung-Abruf-Bank" -a "$BENUTZER" -w || { echo "PIN nicht gespeichert."; read -n 1 -s; exit 1; }
echo
echo "PIN gespeichert. Verbinde mit der Bank …"
BENUTZER="$BENUTZER" .venv/bin/python - <<'PY'
import os, yaml
from quellen import bank
b = os.environ["BENUTZER"]
for f in yaml.safe_load(open("config.yaml", encoding="utf-8"))["firmen"]:
    for k in f.get("bank") or []:
        if str(k["benutzer"]) == b:
            bank.einrichten(k)
PY
echo
read -n 1 -s -r -p "Fertig – Taste drücken zum Schließen …"
