"""Stripe Reporting API: Saldenbericht, Auszahlungsabgleich, Saldenänderungen (CSV im Stripe-Originalformat)."""
import time

from .common import ApiFehler, Monat, anfrage, log, schreibe_bytes

BASIS = "https://api.stripe.com"
BERICHTE = {
    "balance.summary.1": "Saldenbericht",
    "payout_reconciliation.itemized.5": "Auszahlungsabgleich",
    "balance_change_from_activity.itemized.3": "Saldenaenderungen_Einzeln",
}


def test(konto: dict) -> str:
    anfrage("GET", f"{BASIS}/v1/reporting/report_types/balance.summary.1", auth=(konto["api_key"], ""))
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    auth = (konto["api_key"], "")
    s, e = int(monat.start.timestamp()), int(monat.ende.timestamp())
    ergebnisse, fehler = [], []
    for typ, titel in BERICHTE.items():
        try:
            info = anfrage("GET", f"{BASIS}/v1/reporting/report_types/{typ}", auth=auth).json()
            if info["data_available_end"] < e:
                raise RuntimeError("Stripe hat die Daten für den Monat noch nicht fertig – später erneut starten")
            lauf = anfrage("POST", f"{BASIS}/v1/reporting/report_runs", auth=auth, data={
                "report_type": typ,
                "parameters[interval_start]": s,
                "parameters[interval_end]": e,
                "parameters[timezone]": monat.tz.key,
            }).json()
            for _ in range(120):  # max. ~20 Minuten
                if lauf["status"] != "pending":
                    break
                time.sleep(10)
                lauf = anfrage("GET", f"{BASIS}/v1/reporting/report_runs/{lauf['id']}", auth=auth).json()
            if lauf["status"] != "succeeded":
                raise RuntimeError(f"Status {lauf['status']}: {lauf.get('error')}")
            datei = anfrage("GET", lauf["result"]["url"], auth=auth).content
            schreibe_bytes(ziel / f"Stripe_{titel}_{monat.label}.csv", datei)
            ergebnisse.append(titel)
        except (ApiFehler, RuntimeError) as ex:
            log.error("  Stripe %s: %s", typ, ex)
            fehler.append(f"{titel}: {ex}")
    if fehler and not ergebnisse:
        raise RuntimeError("; ".join(fehler))
    return ergebnisse + [f"FEHLER {f}" for f in fehler]
