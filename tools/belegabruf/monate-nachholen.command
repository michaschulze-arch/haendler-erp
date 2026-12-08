#!/bin/bash
# Holt einzelne Monate nach. MONATE und KONTO bei Bedarf anpassen.
# KONTO leer = alle aktiven Konten, sonst nur diese (z. B. "Shopify_sockstock,eBay").
MONATE="2026-09 2026-10 2026-11"
KONTO=""
cd "$(dirname "$0")"
if [ -n "$KONTO" ]; then A=(--konto "$KONTO"); else A=(); fi
: > nachholen.txt
for M in $MONATE; do
  .venv/bin/python abruf.py --monat "$M" "${A[@]}" 2>&1 | tee -a nachholen.txt
done
echo
echo "Fertig. Dieses Fenster kann geschlossen werden."
