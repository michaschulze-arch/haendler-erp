#!/usr/bin/env python3
"""Belegabruf: holt monatlich Berichte, Belege und Umsätze aller Kanäle für die Buchhaltung.

Aufruf:
  python abruf.py                 # Vormonat abrufen
  python abruf.py --monat 2026-11 # bestimmten Monat abrufen
  python abruf.py --test          # nur Zugangsdaten aller Konten prüfen
  python abruf.py --nur amazon,paypal
  python abruf.py --firma Muster   # nur eine Firma
  python abruf.py --konto Shopify_sockstock --test   # nur ein bestimmtes Konto
"""
import argparse
import logging
import sys
import traceback
from datetime import date, datetime
from pathlib import Path

import yaml

from quellen import amazon, bank, billbee, ebay, otto, paypal, shopify, shopware, shopware5, stripe_, tricoma
from quellen.common import Monat, log

QUELLEN = {  # Konfig-Abschnitt -> (Modul, Ordner-Präfix)
    "amazon": (amazon, "Amazon"),
    "ebay": (ebay, "eBay"),
    "shopify": (shopify, "Shopify"),
    "shopware": (shopware, "Shopware"),
    "shopware5": (shopware5, "Shopware"),
    "paypal": (paypal, "PayPal"),
    "stripe": (stripe_, "Stripe"),
    "billbee": (billbee, "Billbee"),
    "tricoma": (tricoma, "tricoma"),
    "bank": (bank, "Bank"),
    "otto": (otto, "OTTO"),
}

# Was (noch) nicht automatisch geht – landet als offene Punkte in der Statusdatei
MANUELL = [  # Standard-Checkliste; je Firma in config.yaml unter "manuell:" überschreibbar
    "Amazon: Gebührenrechnungen je Konto (Seller Central → Steuerdokumente)",
    "eBay: Monatsrechnung",
    "OTTO Market: Kontoauszug und Provisionsabrechnungen (Partner Connect)",
    "Bank: Kontoauszüge aller Geschäftskonten (falls nicht per Bank-Modul oder DATEV-Bankdatenservice)",
    "Belege: Eingangsrechnungen, Karten-/PayPal-Einkaufsbelege, Barbelege, Lohnunterlagen",
]


def vormonat() -> tuple[int, int]:
    h = date.today()
    return (h.year - 1, 12) if h.month == 1 else (h.year, h.month - 1)



def konten(firma: dict):
    """Alle Konten einer Firma als (Abschnitt, Modul, Ordnername, Konto)."""
    for abschnitt, (modul, praefix) in QUELLEN.items():
        for konto in firma.get(abschnitt) or []:
            yield abschnitt, modul, f"{praefix}_{konto['name']}", konto


def firma_abrufen(firma: dict, monat: Monat, ablage: Path, nur=None, nur_konto=None, test=False):
    """Ruft alle aktiven Konten einer Firma für einen Monat ab und schreibt _Status.txt.
    Gibt (Statuszeilen, Anzahl Fehler) zurück. Wird auch vom Händler-ERP verwendet."""
    basis = ablage / firma["name"] / monat.label
    log.info("=== %s (%s) ===", firma["name"], monat.label)
    status, fehler, gesehen = [], 0, set()
    for abschnitt, modul, name, konto in konten(firma):
        if nur and abschnitt not in nur:
            continue
        if konto.get("aktiv", True) is False:
            continue
        if nur_konto and not any(k in name.lower() for k in nur_konto):
            continue
        if name in gesehen:  # zwei Konten gleichen Namens würden sich überschreiben
            fehler += 1
            status.append(f"[FEHLER] {name}: Kontoname doppelt – bitte in config.yaml eindeutig benennen")
            continue
        gesehen.add(name)
        log.info("%s …", name)
        try:
            erg = [modul.test(konto)] if test else modul.abrufen(konto, monat, basis / name)
            teilfehler = any(str(e).startswith("FEHLER") for e in erg)
            fehler += teilfehler
            status.append(f"[{'TEILWEISE' if teilfehler else 'OK'}] {name}: {'; '.join(erg)}")
        except Exception as e:  # ein Konto darf die anderen nicht blockieren
            fehler += 1
            log.error("%s: %s", name, e)
            log.debug(traceback.format_exc())
            status.append(f"[FEHLER] {name}: {e}")
    if test:
        return status, fehler

    basis.mkdir(parents=True, exist_ok=True)
    status_datei = basis / "_Status.txt"
    if (nur or nur_konto) and status_datei.exists():
        # Teil-Abruf: Zeilen der nicht abgerufenen Konten aus der alten Statusliste übernehmen
        alt = status_datei.read_text(encoding="utf-8").splitlines()
        try:
            von_i = alt.index("AUTOMATISCH ABGERUFEN") + 1
            bis_i = alt.index("", von_i)
        except ValueError:
            von_i = bis_i = 0
        neu_namen = {z.split("] ", 1)[1].split(":", 1)[0] for z in status if "] " in z}
        behalten = [z for z in alt[von_i:bis_i] if "] " in z
                    and z.split("] ", 1)[1].split(":", 1)[0] not in neu_namen]
        status = behalten + status
    manuell = firma.get("manuell", MANUELL)
    text = [f"Buchhaltungsunterlagen {monat.label} – {firma['name']}",
            f"Abgerufen: {datetime.now():%d.%m.%Y %H:%M}", "",
            "AUTOMATISCH ABGERUFEN", *(status or ["(noch keine aktiven Konten)"]), "",
            "NOCH MANUELL ABZULEGEN (in diesen Monatsordner)", *[f"[ ] {m}" for m in manuell]]
    status_datei.write_text("\n".join(text), encoding="utf-8")
    log.info("Fertig: %s (%s Fehler)", basis, fehler)
    return status, fehler


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--monat", help="JJJJ-MM, Standard: Vormonat")
    p.add_argument("--config", default=str(Path(__file__).with_name("config.yaml")))
    p.add_argument("--nur", help="nur diese Quellen, z. B. amazon,paypal")
    p.add_argument("--test", action="store_true", help="nur Anmeldung je Konto prüfen")
    p.add_argument("--firma", help="nur diese Firma (Teil des Namens genügt)")
    p.add_argument("--konto", help="nur diese Konten, z. B. Shopify_sockstock,PayPal_SockStock (Teil des Namens genügt)")
    a = p.parse_args()

    cfg = yaml.safe_load(Path(a.config).read_text(encoding="utf-8"))
    jahr, mon = map(int, a.monat.split("-")) if a.monat else vormonat()
    monat = Monat(jahr, mon, cfg.get("zeitzone", "Europe/Berlin"))
    ablage = Path(cfg["ausgabe_ordner"]).expanduser()

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(Path(a.config).with_name("abruf.log"), encoding="utf-8")])

    # Mehrere Firmen: Abschnitt "firmen". Ohne ihn gilt die ganze Datei als eine Firma.
    firmen = cfg.get("firmen") or [{**cfg, "name": cfg.get("firma", "Firma")}]
    nur = {x.strip().lower() for x in a.nur.split(",")} if a.nur else None
    nur_firma = a.firma.lower() if a.firma else None
    nur_konto = [x.strip().lower() for x in a.konto.split(",")] if a.konto else None
    fehler_gesamt = 0

    for firma in firmen:
        if firma.get("aktiv", True) is False:
            continue
        if nur_firma and nur_firma not in firma["name"].lower():
            continue
        status, fehler = firma_abrufen(firma, monat, ablage, nur=nur, nur_konto=nur_konto, test=a.test)
        fehler_gesamt += fehler
        if a.test:
            print(f"\n{firma['name']}:\n  " + ("\n  ".join(status) or "(keine aktiven Konten)"))

    return 1 if fehler_gesamt else 0


if __name__ == "__main__":
    sys.exit(main())
