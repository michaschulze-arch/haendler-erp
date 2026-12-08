"""eBay Sell Finances API: Transaktionen und Auszahlungen des Monats."""
import base64
from datetime import timedelta

from .common import Monat, anfrage, schreibe_csv, schreibe_json

SCOPE = "https://api.ebay.com/oauth/api_scope/sell.finances"
FIN = "https://apiz.ebay.com/sell/finances/v1"


def _token(konto: dict) -> str:
    basic = base64.b64encode(f"{konto['client_id']}:{konto['client_secret']}".encode()).decode()
    r = anfrage("POST", "https://api.ebay.com/identity/v1/oauth2/token",
                headers={"Authorization": f"Basic {basic}",
                         "Content-Type": "application/x-www-form-urlencoded"},
                data={"grant_type": "refresh_token", "refresh_token": konto["refresh_token"], "scope": SCOPE})
    return r.json()["access_token"]


def test(konto: dict) -> str:
    _token(konto)
    return "Anmeldung ok"


def _alle(kopf, pfad, feld, filt, limit):
    daten, offset = [], 0
    while True:
        j = anfrage("GET", f"{FIN}/{pfad}", headers=kopf,
                    params={"filter": filt, "limit": limit, "offset": offset}).json()
        teil = j.get(feld, [])
        daten += teil
        offset += limit
        if not teil or offset >= j.get("total", 0):
            return daten


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    kopf = {"Authorization": f"Bearer {_token(konto)}",
            "X-EBAY-C-MARKETPLACE-ID": konto.get("marktplatz", "EBAY_DE")}
    # eBay-Filter sind inklusive: bis 1 ms vor Monatsende
    von = Monat.iso_z(monat.start, ms=True)
    bis = Monat.iso_z(monat.ende - timedelta(milliseconds=1), ms=True)

    trans = _alle(kopf, "transaction", "transactions", f"transactionDate:[{von}..{bis}]", 1000)
    auszahl = _alle(kopf, "payout", "payouts", f"payoutDate:[{von}..{bis}]", 200)
    schreibe_json(ziel / f"eBay_Transaktionen_{monat.label}.json", trans)
    schreibe_csv(ziel / f"eBay_Transaktionen_{monat.label}.csv", trans)
    schreibe_json(ziel / f"eBay_Auszahlungen_{monat.label}.json", auszahl)
    schreibe_csv(ziel / f"eBay_Auszahlungen_{monat.label}.csv", auszahl)
    return [f"{len(trans)} Transaktionen", f"{len(auszahl)} Auszahlungen"]
