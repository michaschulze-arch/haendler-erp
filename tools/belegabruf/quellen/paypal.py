"""PayPal Transaction Search API: alle Transaktionen eines Kontos im Monat (auch private/gemischte)."""
from .common import Monat, anfrage, schreibe_csv, schreibe_json

BASIS = "https://api-m.paypal.com"


def _token(konto: dict) -> str:
    r = anfrage("POST", f"{BASIS}/v1/oauth2/token",
                auth=(konto["client_id"], konto["client_secret"]),
                data={"grant_type": "client_credentials"})
    return r.json()["access_token"]


def test(konto: dict) -> str:
    _token(konto)
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    kopf = {"Authorization": f"Bearer {_token(konto)}"}
    alle, seite = [], 1
    while True:
        j = anfrage("GET", f"{BASIS}/v1/reporting/transactions", headers=kopf, params={
            "start_date": Monat.iso_z(monat.start),
            "end_date": Monat.iso_z(monat.letzte_sekunde),
            "fields": "all",
            "page_size": 500,
            "page": seite,
        }).json()
        alle += j.get("transaction_details", [])
        if seite >= j.get("total_pages", 1):
            break
        seite += 1

    schreibe_json(ziel / f"PayPal_Transaktionen_{monat.label}.json", alle)
    n = schreibe_csv(ziel / f"PayPal_Transaktionen_{monat.label}.csv", alle)

    # Kontostand zu Monatsbeginn und -ende (zur Abstimmung)
    salden = {}
    for name, zeit in (("anfang", monat.start), ("ende", monat.letzte_sekunde)):
        try:
            salden[name] = anfrage("GET", f"{BASIS}/v1/reporting/balances", headers=kopf,
                                   params={"as_of_time": Monat.iso_z(zeit)}).json()
        except Exception as e:  # Salden sind Zusatz, kein Abbruchgrund
            salden[name] = {"fehler": str(e)}
    schreibe_json(ziel / f"PayPal_Salden_{monat.label}.json", salden)
    return [f"{n} Transaktionen"]
