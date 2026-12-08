"""tricoma Import/Export-API: führt den Export aus, der mit dem Zugriffspunkt verknüpft ist, und speichert ihn unverändert.

Einrichtung in tricoma: Import/Export → Einstellungen → Externer Zugriff / API → Zugriffspunkt vom Typ „API Zugriff“.
Welche Daten (und welcher Zeitraum) exportiert werden, legt die verknüpfte Exportvorlage in tricoma fest.

Anmeldung laut tricoma-Beispiel (PHP):  X-tricoma-API-Auth = md5(crypt(token, timestamp))
PHP-crypt mit einem Zeitstempel als Salt ist das klassische DES-crypt (Salt = erste 2 Zeichen).
"""
import hashlib
import time

from .common import ApiFehler, Monat, anfrage, schreibe_bytes

FEHLER = {
    401: "Zugangs-ID unbekannt",
    402: "Prüfsumme leer",
    403: "Zeitstempel abgelaufen (Uhrzeit des Rechners prüfen)",
    404: "Aufgabe ungültig",
}


def _pruefsumme(token: str, ts: int) -> str:
    from passlib.hash import des_crypt  # reines Python, funktioniert auch ohne das alte crypt-Modul
    c = des_crypt.using(salt=str(ts)[:2]).hash(token)
    return hashlib.md5(c.encode()).hexdigest()


def _export(konto: dict) -> bytes:
    ts = int(time.time())
    url = f"https://{konto['domain'].replace('https://', '').strip('/')}/modul.php?modul=imexport&modulkat=api"
    kopf = {
        "X-tricoma-API-Version": "1.0",
        "X-tricoma-API-ID": str(konto["zugangs_id"]),
        "X-tricoma-API-Task": "export",
        "X-tricoma-API-Timestamp": str(ts),
        "X-tricoma-API-Auth": _pruefsumme(str(konto["token"]), ts),
    }
    try:
        return anfrage("GET", url, headers=kopf, timeout=900).content
    except ApiFehler as e:
        if e.status in FEHLER:
            raise RuntimeError(f"tricoma: {FEHLER[e.status]} (HTTP {e.status})") from e
        raise


def test(konto: dict) -> str:
    inhalt = _export(konto)
    return f"Anmeldung ok ({len(inhalt)} Bytes Export)"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    inhalt = _export(konto)
    endung = konto.get("dateiendung", "csv")
    schreibe_bytes(ziel / f"tricoma_Export_{monat.label}.{endung}", inhalt)
    zeilen = inhalt.count(b"\n")
    return [f"Export gespeichert ({zeilen} Zeilen)"]
