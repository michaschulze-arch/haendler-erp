"""OTTO Market Receipts-API (v3): Kundenrechnungen (PURCHASE) und Erstattungsbelege (REFUND, PARTIAL_REFUND)
eines Monats – als Liste (CSV/JSON) und auf Wunsch jede Rechnung als PDF im OTTO-Originalformat.

Zugang: OTTO Partner Connect → API-Zugriff → Live → „Neue App erstellen“ mit Scope „receipts“.
Provisionsabrechnungen/Kontoauszug von OTTO gibt es nicht über diese Schnittstelle.
"""
from datetime import timedelta

from .common import Monat, anfrage, schreibe_bytes, schreibe_csv, schreibe_json

BASIS = "https://api.otto.market"


def _token(konto: dict) -> str:
    r = anfrage("POST", f"{BASIS}/v1/token", data={
        "grant_type": "client_credentials",
        "client_id": konto["client_id"],
        "client_secret": konto["client_secret"],
        "scope": "receipts",
    })
    return r.json()["access_token"]


def test(konto: dict) -> str:
    kopf = {"Authorization": f"Bearer {_token(konto)}"}
    anfrage("GET", f"{BASIS}/v3/receipts", headers=kopf, params={"limit": 1})
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    kopf = {"Authorization": f"Bearer {_token(konto)}"}
    params = {
        "from": monat.start.strftime("%Y-%m-%d"),
        "to": (monat.ende - timedelta(days=1)).strftime("%Y-%m-%d"),
        "receiptTypes": "PURCHASE,REFUND,PARTIAL_REFUND",
        "limit": 128,
    }
    url, belege = f"{BASIS}/v3/receipts", []
    while url:
        j = anfrage("GET", url, headers=kopf, params=params).json()
        belege += j.get("resources", [])
        weiter = next((l.get("href") for l in j.get("links", []) if l.get("rel") == "next"), None)
        url, params = (BASIS + weiter if weiter and weiter.startswith("/") else weiter), None

    schreibe_json(ziel / f"OTTO_Belege_{monat.label}.json", belege)
    schreibe_csv(ziel / f"OTTO_Belege_{monat.label}.csv", belege)
    erg = [f"{len(belege)} Belege"]

    if konto.get("pdf", True):
        n = 0
        for b in belege:
            nr = b.get("receiptNumber")
            if nr:
                pdf = anfrage("GET", f"{BASIS}/v3/receipts/{nr}.pdf", headers=kopf).content
                schreibe_bytes(ziel / "PDF" / f"{nr}.pdf", pdf)
                n += 1
        erg.append(f"{n} PDFs")
    return erg
