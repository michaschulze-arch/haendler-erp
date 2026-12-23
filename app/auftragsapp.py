"""Übergabe einer Lieferantenbestellung an die App „Socken-Aufträge“ (Rubrik Sockenshoppen).

Grundsatz wie beim E-Mail-Versand: Es geht nichts automatisch raus. Die Übergabe braucht eine
Bestätigung, und in der App wartet die Bestellung noch einmal auf die Freigabe.
"""
from datetime import datetime
from urllib.parse import urlparse

import httpx
from sqlalchemy import select

from . import settings as einst
from .config import Config
from .models import Product
from .purchasing import PurchaseError, load

KEY = "auftragsapp"


def verbindung(cfg: Config, s) -> dict:
    return einst.get(cfg, s, KEY, {}) or {}


def speichern(cfg: Config, s, url: str, schluessel: str) -> None:
    url = url.strip().rstrip("/")
    u = urlparse(url)
    lokal = u.hostname in ("localhost", "127.0.0.1")
    if not u.hostname or u.username or u.path or u.query or (u.scheme != "https" and not (lokal and u.scheme == "http")):
        raise PurchaseError("Bitte die Adresse der App mit https:// eintragen, ohne Zusatz dahinter")
    alt = verbindung(cfg, s)
    if not schluessel.strip() and alt.get("url") != url:
        raise PurchaseError("Bei einer neuen Adresse bitte auch den Schlüssel eintragen")
    neu = schluessel.strip() or alt.get("schluessel", "")
    if not neu:
        raise PurchaseError("Bitte den Schlüssel aus der App eintragen (Konto, „ERP verbinden“)")
    einst.put(cfg, s, KEY, {"url": url, "schluessel": neu})


def daten(s, po, termin: str = "") -> dict:
    artikel = {p.id: p for p in s.scalars(select(Product).where(
        Product.id.in_([i.product_id for i in po.items if i.product_id]))).all()}
    positionen = []
    for i in po.items:
        p = artikel.get(i.product_id)
        positionen.append({"sku": i.sku, "name": i.name or "", "ean": i.ean or "",
                           "groesse": (p.variant_label if p else "") or "", "menge": i.qty_ordered})
    return {"nummer": po.number, "titel": f"{po.supplier.name} {po.number}", "firma": po.company.name,
            "hinweis": po.note or "", "termin": termin, "positionen": positionen}


def uebergeben(cfg: Config, s, po_id: int, confirmed: bool, termin: str = "") -> str:
    if not confirmed:
        raise PurchaseError("Bitte bestätigen Sie, dass Sie die Bestellung geprüft haben")
    if termin:
        try:
            datetime.strptime(termin, "%Y-%m-%d")
        except ValueError:
            raise PurchaseError("Der Termin ist kein gültiges Datum") from None
    po = load(s, po_id)
    if po.status != "entwurf":
        raise PurchaseError("Diese Bestellung wurde bereits versendet")
    if not po.items:
        raise PurchaseError("Die Bestellung hat keine Positionen")
    v = verbindung(cfg, s)
    if not v.get("schluessel"):
        raise PurchaseError("Die Auftrags-App ist noch nicht verbunden (Einkauf, unten auf der Seite)")
    try:
        r = httpx.post(v["url"] + "/api/erp", json=daten(s, po, termin), timeout=20, follow_redirects=False,
                       headers={"Authorization": "Bearer " + v["schluessel"], "X-App": "1"})
    except httpx.HTTPError as e:
        raise PurchaseError(f"Die Auftrags-App ist nicht erreichbar ({type(e).__name__})") from None
    try:
        antwort = r.json()
    except ValueError:
        antwort = {}
    if r.status_code != 200 or not antwort.get("ok"):
        raise PurchaseError(antwort.get("message") or f"Die Auftrags-App hat abgelehnt ({r.status_code})")
    po.status, po.sent_to, po.sent_at = "gesendet", "Auftrags-App", datetime.utcnow()
    s.commit()
    return v["url"] + str(antwort.get("pfad", ""))
