"""Billbee API: Rechnungsausgangsliste und Bestellungen des Monats über alle in Billbee angebundenen Kanäle
(Amazon, eBay, OTTO, Shopify, Shopware …).

Zugang: API-Schlüssel (bei Billbee-Support anfordern) + Billbee-Benutzername + API-Passwort
(Billbee → Einstellungen → API). Billbee erlaubt max. 2 Anfragen/Sekunde je Endpunkt.
"""
import time

from .common import Monat, anfrage, schreibe_csv, schreibe_json

BASIS = "https://api.billbee.io/api/v1"


def _kopf(konto: dict) -> dict:
    return {"X-Billbee-Api-Key": konto["api_key"], "Accept": "application/json"}


def _get(konto: dict, pfad: str, params: dict) -> dict:
    time.sleep(0.6)  # Ratenlimit einhalten
    j = anfrage("GET", BASIS + pfad, headers=_kopf(konto),
                auth=(konto["benutzer"], konto["api_passwort"]), params=params).json()
    if j.get("ErrorCode"):
        raise RuntimeError(f"Billbee: {j.get('ErrorMessage')} (Code {j.get('ErrorCode')})")
    return j


def _alle(konto, pfad, params):
    daten, seite = [], 1
    while True:
        j = _get(konto, pfad, {**params, "page": seite, "pageSize": 250})
        daten += j.get("Data") or []
        if seite >= (j.get("Paging") or {}).get("TotalPages", 1):
            return daten
        seite += 1


def test(konto: dict) -> str:
    _get(konto, "/orders", {"page": 1, "pageSize": 1})
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    von, bis = Monat.iso_z(monat.start), Monat.iso_z(monat.letzte_sekunde)
    erg = []

    rechnungen = _alle(konto, "/orders/invoices",
                       {"minInvoiceDate": von, "maxInvoiceDate": bis,
                        "includePositions": "true" if konto.get("positionen") else "false"})
    schreibe_json(ziel / f"Billbee_Rechnungen_{monat.label}.json", rechnungen)
    schreibe_csv(ziel / f"Billbee_Rechnungen_{monat.label}.csv", rechnungen)
    erg.append(f"{len(rechnungen)} Rechnungen")

    if konto.get("bestellungen", True):
        best = _alle(konto, "/orders", {"minOrderDate": von, "maxOrderDate": bis})
        schreibe_json(ziel / f"Billbee_Bestellungen_{monat.label}.json", best)
        zeilen = [{
            "Bestellnummer": o.get("OrderNumber"), "Bestelldatum": o.get("CreatedAt"),
            "Rechnungsnummer": f"{o.get('InvoiceNumberPrefix') or ''}{o.get('InvoiceNumber') or ''}"
                               f"{o.get('InvoiceNumberPostfix') or ''}",
            "Rechnungsdatum": o.get("InvoiceDate"), "Bezahlt am": o.get("PayedAt"),
            "Kanal": (o.get("Seller") or {}).get("Platform"), "Shop": (o.get("Seller") or {}).get("BillbeeShopName"),
            "Betrag": o.get("TotalCost"), "Versandkosten": o.get("ShippingCost"),
            "Waehrung": o.get("Currency"), "Status": o.get("State"),
            "Lieferland": (o.get("ShippingAddress") or {}).get("CountryISO2"),
            "Rechnungsland": (o.get("InvoiceAddress") or {}).get("CountryISO2"),
            "Zahlart": o.get("PaymentMethod"),
        } for o in best]
        schreibe_csv(ziel / f"Billbee_Bestellungen_{monat.label}.csv", zeilen)
        erg.append(f"{len(zeilen)} Bestellungen")
    return erg
