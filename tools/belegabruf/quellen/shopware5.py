"""Shopware 5 REST-API: Bestellungen/Rechnungen des Monats mit Betrag, Steuersatz, Lieferland, Rechnungsnummer.

Zugang: Shopware-Backend → Einstellungen → Benutzerverwaltung → Benutzer bearbeiten →
„API-Zugang“ aktivieren. Benutzername + angezeigter API-Schlüssel (Digest-Anmeldung).
"""
import time
from datetime import timedelta

import requests

from .common import ApiFehler, Monat, anfrage, log, schreibe_csv, schreibe_json

DOKUMENT_TYPEN = {1: "Rechnung", 2: "Lieferschein", 3: "Gutschrift", 4: "Storno"}


_ART = {}  # je Shop gemerkt: "digest" oder "basic"


def _auth(konto, art):
    cls = requests.auth.HTTPDigestAuth if art == "digest" else requests.auth.HTTPBasicAuth
    return cls(konto["benutzer"], konto["api_schluessel"])


def _get(konto, pfad, params=None):
    url = konto["url"].rstrip("/") + "/api/" + pfad
    arten = [_ART[url.split("/api/")[0]]] if url.split("/api/")[0] in _ART else ["digest", "basic"]
    for art in arten:
        try:
            j = anfrage("GET", url, auth=_auth(konto, art), params=params or {}).json()
            _ART[url.split("/api/")[0]] = art
            break
        except ApiFehler as e:
            if e.status != 401 or art == arten[-1]:
                raise
            log.info("  Shopware: Digest-Anmeldung abgelehnt, versuche Basic …")
    if j.get("success") is False:
        raise RuntimeError(f"Shopware: {j.get('message')}")
    return j


def test(konto: dict) -> str:
    _get(konto, "orders", {"limit": 1})
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    # Shopware 5 speichert Zeiten in Shop-Ortszeit
    von = monat.start.strftime("%Y-%m-%d %H:%M:%S")
    bis = (monat.ende - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
    filt = {
        "filter[0][property]": "orderTime", "filter[0][expression]": ">=", "filter[0][value]": von,
        "filter[1][property]": "orderTime", "filter[1][expression]": "<=", "filter[1][value]": bis,
        "sort[0][property]": "orderTime", "sort[0][direction]": "ASC",
    }
    liste, start = [], 0
    while True:
        j = _get(konto, "orders", {**filt, "limit": 100, "start": start})
        teil = j.get("data") or []
        liste += teil
        start += 100
        if not teil or start >= j.get("total", 0):
            break

    details, zeilen = [], []
    for o in liste:
        if str(o.get("number", "0")) == "0":  # abgebrochene Bestellungen ohne Nummer
            continue
        d = _get(konto, f"orders/{o['id']}").get("data", {})
        details.append(d)
        time.sleep(0.1)
        steuer = {}
        for pos in d.get("details") or []:
            satz = pos.get("taxRate")
            steuer[satz] = steuer.get(satz, 0) + float(pos.get("price") or 0) * int(pos.get("quantity") or 0)
        docs = d.get("documents") or []

        def nummern(typ):
            return ", ".join(str(x.get("documentId") or x.get("docId") or "")
                             for x in docs if int(x.get("typeId") or 0) == typ)

        zeilen.append({
            "Bestellnummer": d.get("number"),
            "Datum": d.get("orderTime"),
            "Rechnungsnummer": nummern(1),
            "Gutschrift": nummern(3),
            "Storno": nummern(4),
            "Betrag brutto": d.get("invoiceAmount"),
            "Betrag netto": d.get("invoiceAmountNet"),
            "Versandkosten brutto": d.get("invoiceShipping"),
            "Versandkosten netto": d.get("invoiceShippingNet"),
            "Positionen je Steuersatz (brutto)": " | ".join(f"{k}%: {v:.2f}" for k, v in sorted(steuer.items(), key=lambda x: float(x[0] or 0))),
            "Waehrung": d.get("currency"),
            "Lieferland": ((d.get("shipping") or {}).get("country") or {}).get("iso", ""),
            "Rechnungsland": ((d.get("billing") or {}).get("country") or {}).get("iso", ""),
            "USt-IdNr": (d.get("billing") or {}).get("vatId", "") or "",
            "Bestellstatus": (d.get("orderStatus") or {}).get("name", d.get("orderStatusId")),
            "Zahlstatus": (d.get("paymentStatus") or {}).get("name", d.get("paymentStatusId")),
            "Zahlart": (d.get("payment") or {}).get("description", ""),
            "Netto-Bestellung": d.get("net"),
            "Steuerfrei": d.get("taxFree"),
        })
    schreibe_json(ziel / f"Shopware_Bestellungen_{monat.label}.json", details)
    n = schreibe_csv(ziel / f"Shopware_Bestellungen_{monat.label}.csv", zeilen)
    return [f"{n} Bestellungen"]
