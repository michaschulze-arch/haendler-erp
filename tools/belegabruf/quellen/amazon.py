"""Amazon Seller Central über die SP-API: Abrechnungsbericht V2 und USt-Transaktionsbericht (AVTR).

Die Dateien werden im Originalformat gespeichert (so wie Amazon sie liefert).
"""
import gzip
import time
from datetime import datetime, timedelta

from .common import UTC, ApiFehler, Monat, anfrage, log, parse_iso, schreibe_bytes

ENDPUNKTE = {
    "eu": "https://sellingpartnerapi-eu.amazon.com",
    "na": "https://sellingpartnerapi-na.amazon.com",
    "fe": "https://sellingpartnerapi-fe.amazon.com",
}
MARKTPLATZ_DE = "A1PA6795UKMFR9"
REPORTS = "/reports/2021-06-30"


class SPAPI:
    def __init__(self, konto: dict):
        self.k = konto
        self.basis = ENDPUNKTE[konto.get("region", "eu")]
        self._token, self._ablauf = None, 0.0

    def token(self) -> str:
        if self._token and time.time() < self._ablauf - 60:
            return self._token
        r = anfrage("POST", "https://api.amazon.com/auth/o2/token", data={
            "grant_type": "refresh_token",
            "refresh_token": self.k["refresh_token"],
            "client_id": self.k["client_id"],
            "client_secret": self.k["client_secret"],
        })
        j = r.json()
        self._token, self._ablauf = j["access_token"], time.time() + j.get("expires_in", 3600)
        return self._token

    def _kopf(self):
        return {"x-amz-access-token": self.token(), "content-type": "application/json"}

    def get(self, pfad, **kw):
        return anfrage("GET", self.basis + pfad, headers=self._kopf(), **kw)

    def post(self, pfad, **kw):
        return anfrage("POST", self.basis + pfad, headers=self._kopf(), **kw)

    def dokument(self, doc_id: str) -> bytes:
        meta = self.get(f"{REPORTS}/documents/{doc_id}").json()
        inhalt = anfrage("GET", meta["url"]).content
        if meta.get("compressionAlgorithm") == "GZIP":
            inhalt = gzip.decompress(inhalt)
        return inhalt


def abrechnungen(api: SPAPI, monat: Monat, ziel) -> str:
    """Alle Abrechnungen (Settlements), deren Abrechnungszeitraum im Monat ENDET.
    Amazon erzeugt diese Berichte selbst; wir laden nur herunter."""
    jetzt = datetime.now(UTC) - timedelta(minutes=2)
    bis = min(monat.ende + timedelta(days=7), jetzt)
    params = {
        "reportTypes": "GET_V2_SETTLEMENT_REPORT_DATA_FLAT_FILE_V2",
        "createdSince": Monat.iso_z(monat.start),
        "createdUntil": Monat.iso_z(bis),
        "pageSize": 100,
    }
    berichte = []
    while True:
        j = api.get(f"{REPORTS}/reports", params=params).json()
        berichte += j.get("reports", [])
        if not j.get("nextToken"):
            break
        params = {"nextToken": j["nextToken"]}

    anzahl = 0
    for b in berichte:
        if b.get("processingStatus") != "DONE" or not b.get("reportDocumentId"):
            continue
        ende = parse_iso(b["dataEndTime"])
        if not monat.enthaelt(ende):
            continue
        name = (f"Abrechnung_V2_{b['dataStartTime'][:10]}_bis_{b['dataEndTime'][:10]}"
                f"_{b['reportId']}.txt")
        schreibe_bytes(ziel / name, api.dokument(b["reportDocumentId"]))
        anzahl += 1
        time.sleep(1)
    return f"{anzahl} Abrechnung(en)"


def avtr(api: SPAPI, monat: Monat, ziel, max_minuten: int = 45) -> str:
    """USt-Transaktionsbericht anfordern, warten, herunterladen.
    Braucht die Rolle 'Tax Remittance' (bei Amazon gesondert zu beantragen)."""
    try:
        r = api.post(f"{REPORTS}/reports", json={
            "reportType": "GET_VAT_TRANSACTION_DATA",
            "dataStartTime": Monat.iso_z(monat.start),
            "dataEndTime": Monat.iso_z(monat.letzte_sekunde),
            "marketplaceIds": [api.k.get("marktplatz", MARKTPLATZ_DE)],
        })
    except ApiFehler as e:
        if e.status in (401, 403):
            raise RuntimeError("AVTR: keine Berechtigung – der App fehlt vermutlich die Rolle "
                               "'Tax Remittance'. Bis dahin AVTR manuell in Seller Central laden.") from e
        raise
    rid = r.json()["reportId"]
    log.info("  AVTR angefordert (%s), warte auf Amazon …", rid)
    frist = time.time() + max_minuten * 60
    while time.time() < frist:
        time.sleep(30)
        s = api.get(f"{REPORTS}/reports/{rid}").json()
        status = s.get("processingStatus")
        if status == "DONE":
            name = f"AVTR_{monat.label}_{rid}.csv"
            schreibe_bytes(ziel / name, api.dokument(s["reportDocumentId"]))
            return "AVTR geladen"
        if status == "CANCELLED":
            return "AVTR: keine Daten für den Monat (von Amazon abgebrochen)"
        if status == "FATAL":
            detail = ""
            if s.get("reportDocumentId"):
                detail = api.dokument(s["reportDocumentId"])[:500].decode("utf-8", "replace")
            raise RuntimeError(f"AVTR fehlgeschlagen (FATAL) {detail}")
    raise RuntimeError(f"AVTR nach {max_minuten} Min. noch nicht fertig – später erneut starten")


def test(konto: dict) -> str:
    SPAPI(konto).token()
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    api = SPAPI(konto)
    ergebnisse = [abrechnungen(api, monat, ziel)]
    if konto.get("avtr", True):
        ergebnisse.append(avtr(api, monat, ziel))
    return ergebnisse
