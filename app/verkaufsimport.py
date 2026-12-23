"""Alte Verkäufe aus einer CSV-Datei (Tricoma, JTL-Wawi, Marktplatz-Berichte) für die Einkaufsplanung.

Die Zahlen fließen nur in Auswertung und Bestellvorschläge, nicht in Bestand oder Buchhaltung."""
from datetime import datetime

from sqlalchemy import select

from . import importer
from .models import SalesLine

COLUMNS = {
    "day": ("bestelldatum", "auftragsdatum", "datum", "erstellt", "order date", "date", "purchase-date"),
    "order": ("bestellnummer", "externe auftragsnummer", "auftragsnummer", "bestellnr", "order-id", "order number"),
    "sku": ("artikelnummer", "artikelnr", "sku", "art.nr"),
    "ean": ("ean", "gtin"),
    "qty": ("menge", "anzahl", "stück", "quantity", "quantity-purchased"),
    "title": ("artikelname", "bezeichnung", "titel", "name", "product-name"),
    "platform": ("plattform", "verkaufskanal", "kanal", "shop", "sales-channel"),
}


class ImportFehler(Exception):
    pass


def _columns(header: list[str]) -> dict[str, int]:
    low = [h.strip().lower() for h in header]
    found = {}
    for field, names in COLUMNS.items():
        for name in names:
            if name in low:
                found[field] = low.index(name)
                break
    missing = [n for f, n in (("day", "Datum"), ("order", "Bestellnummer"), ("qty", "Menge")) if f not in found]
    if "sku" not in found and "ean" not in found:
        missing.append("Artikelnummer oder EAN")
    if missing:
        raise ImportFehler(f"Spalten fehlen: {', '.join(missing)}. Gefunden: {', '.join(header)}")
    return found


def _day(v: str) -> datetime | None:
    v = v.strip().replace("T", " ").split(" ")[0]
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y", "%d/%m/%Y"):
        try:
            return datetime.strptime(v, fmt)
        except ValueError:
            pass
    return None


def importieren(s, company_id: int, text: str) -> dict:
    header, rows = importer.parse(text)
    if not header:
        raise ImportFehler("Die Datei ist leer")
    col = _columns(header)
    # Bestellungen, die schon da sind (Billbee, ERP, früherer Import), nicht doppelt zählen
    known = {r for (r,) in s.execute(select(SalesLine.order_ref).where(SalesLine.company_id == company_id))}
    res = {"neu": 0, "doppelt": 0, "unlesbar": 0}
    for row in rows:
        def get(field):
            i = col.get(field)
            return row[i].strip() if i is not None and i < len(row) else ""

        day, qty, ref = _day(get("day")), importer._num(get("qty")), get("order")[:100]
        if not day or not qty or not ref or not (get("sku") or get("ean")):
            res["unlesbar"] += 1
        elif ref in known:
            res["doppelt"] += 1
        else:
            s.add(SalesLine(company_id=company_id, day=day, source="csv", order_ref=ref, sku=get("sku")[:100],
                            ean=get("ean")[:20], qty=int(qty), title=get("title")[:300],
                            platform=get("platform")[:50], gross=0))
            res["neu"] += 1
    s.commit()
    return res
