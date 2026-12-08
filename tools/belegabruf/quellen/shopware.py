"""Shopware 6 Admin-API: Bestellungen/Rechnungen des Monats mit Betrag, Steuersatz und Lieferland."""
from .common import UTC, Monat, anfrage, schreibe_csv


def _token(konto: dict) -> str:
    r = anfrage("POST", konto["url"].rstrip("/") + "/api/oauth/token", json={
        "grant_type": "client_credentials",
        "client_id": konto["client_id"],
        "client_secret": konto["client_secret"],
    })
    return r.json()["access_token"]


def test(konto: dict) -> str:
    _token(konto)
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    url = konto["url"].rstrip("/") + "/api/search/order"
    kopf = {"Authorization": f"Bearer {_token(konto)}", "Accept": "application/json"}
    von = monat.start.astimezone(UTC).isoformat()
    bis = monat.ende.astimezone(UTC).isoformat()
    kriterien = {
        "limit": 200,
        "filter": [{"type": "range", "field": "orderDateTime", "parameters": {"gte": von, "lt": bis}}],
        "sort": [{"field": "orderDateTime", "order": "ASC"}],
        "associations": {
            "currency": {}, "stateMachineState": {},
            "billingAddress": {"associations": {"country": {}}},
            "deliveries": {"associations": {"shippingOrderAddress": {"associations": {"country": {}}}}},
            "documents": {"associations": {"documentType": {}}},
            "transactions": {"associations": {"paymentMethod": {}}},
        },
        "total-count-mode": 1,
    }
    bestellungen, seite = [], 1
    while True:
        j = anfrage("POST", url, headers=kopf, json={**kriterien, "page": seite}).json()
        daten = j.get("data", [])
        bestellungen += daten
        if len(daten) < kriterien["limit"]:
            break
        seite += 1

    zeilen = []
    for o in bestellungen:
        docs = o.get("documents") or []

        def nummern(typ):
            return ", ".join(
                str(d.get("documentNumber") or (d.get("config") or {}).get("documentNumber") or "")
                for d in docs if (d.get("documentType") or {}).get("technicalName") == typ)

        steuern = ((o.get("price") or {}).get("calculatedTaxes")) or []
        lieferungen = o.get("deliveries") or [{}]
        land = (((lieferungen[0] or {}).get("shippingOrderAddress") or {}).get("country") or {}).get("iso", "")
        zahlarten = {((t.get("paymentMethod") or {}).get("name") or "") for t in (o.get("transactions") or [])}
        zeilen.append({
            "Bestellnummer": o.get("orderNumber"),
            "Datum": o.get("orderDateTime"),
            "Rechnungsnummer": nummern("invoice"),
            "Gutschrift": nummern("credit_note"),
            "Storno": nummern("storno"),
            "Betrag brutto": o.get("amountTotal"),
            "Betrag netto": o.get("amountNet"),
            "Versandkosten": (o.get("shippingCosts") or {}).get("totalPrice", ""),
            "Steuersaetze": " | ".join(f"{t.get('taxRate')}%: {t.get('tax')}" for t in steuern),
            "Waehrung": (o.get("currency") or {}).get("isoCode", ""),
            "Lieferland": land,
            "Rechnungsland": ((o.get("billingAddress") or {}).get("country") or {}).get("iso", ""),
            "Status": (o.get("stateMachineState") or {}).get("technicalName", ""),
            "Zahlart": ", ".join(sorted(z for z in zahlarten if z)),
        })
    n = schreibe_csv(ziel / f"Shopware_Bestellungen_{monat.label}.csv", zeilen)
    return [f"{n} Bestellungen"]
