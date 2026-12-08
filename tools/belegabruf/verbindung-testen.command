#!/bin/bash
# Prüft die Anmeldung. KONTO leer = alle aktiven Konten, sonst nur diese (z. B. "Shopify_sockstock,eBay").
KONTO=""
cd "$(dirname "$0")"
if [ -n "$KONTO" ]; then A=(--konto "$KONTO"); else A=(); fi
.venv/bin/python abruf.py --test "${A[@]}" 2>&1 | tee test-ergebnis.txt
echo
echo "Fertig. Dieses Fenster kann geschlossen werden."
