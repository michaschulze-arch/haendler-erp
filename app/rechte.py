"""Berechtigungen je Bereich. Admins dürfen alles; alle anderen nur, was angehakt ist.
Was hier keinem Bereich zugeordnet ist (Einstellungen, Protokoll, Regeln, Abruf …), bleibt Admins vorbehalten."""
import re

BEREICHE = [("bestellungen", "Bestellungen & Labels"), ("packen", "Packen"), ("retouren", "Retouren"),
            ("rechnungen", "Rechnungen"), ("zahlungen", "Zahlungen & Erstattungen"), ("lager", "Artikel & Lager"),
            ("einkauf", "Einkauf"), ("auswertungen", "Auswertungen & Statistik"), ("buchhaltung", "Buchhaltung & Archiv"),
            ("shop", "Eigener Shop & Angebote"), ("datenschutz", "Kundendaten (Datenschutz)")]
LAGER = ["bestellungen", "packen", "retouren"]  # Vorgabe und bisherige Rolle „Lager“

_SEGMENT = {"bestellung": "bestellungen", "bestellungen": "bestellungen", "stapel": "bestellungen",
            "druck": "bestellungen", "labels": "bestellungen", "versandmeldung": "bestellungen",
            "packen": "packen", "retoure": "retouren", "retouren": "retouren", "rechnungen": "rechnungen",
            "rechnung": "rechnungen", "zahlungen": "zahlungen", "lager": "lager", "lieferanten": "lager",
            "bestand": "lager", "einkauf": "einkauf", "einkaufsplanung": "einkauf", "auswertungen": "auswertungen",
            "buchhaltung": "buchhaltung", "billbee-archiv": "buchhaltung", "inhalte": "shop", "shops": "shop",
            "datenschutz": "datenschutz"}
_FREE = {"", "media", "logout"}


def allowed(role: str, rights: list[str], method: str, path: str) -> bool:
    if role == "admin":
        return True
    segment = path.split("/")[1] if "/" in path else ""
    if segment in _FREE:
        return True
    if re.fullmatch(r"/(bestellung|retoure)/\d+/(erstatten|bezahlt)", path):
        return "zahlungen" in rights  # Geld zurückzahlen oder als bezahlt buchen
    if method == "GET" and re.fullmatch(r"/rechnung/\d+\.pdf", path):
        return bool({"rechnungen", "bestellungen"} & set(rights))
    return _SEGMENT.get(segment) in rights
