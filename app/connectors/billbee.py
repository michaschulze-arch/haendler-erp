"""Billbee als Übergangs-Quelle: Bestellungen aller in Billbee angebundenen Kanäle abholen
(Amazon, OTTO, eBay, Shopware, Shopify …), solange die Kanäle noch nicht direkt angeschlossen sind.

Benötigt: API-Schlüssel (bei Billbee-Support anfordern), Billbee-Benutzername (E-Mail) und API-Passwort
(Billbee → Einstellungen → API). Billbee erlaubt höchstens 2 Anfragen pro Sekunde je Endpunkt.

Wichtig im Parallelbetrieb: Billbee schreibt weiter seine eigenen Rechnungen – daher für dieses Konto
im ERP „Rechnungen erstellen“ ausschalten, sonst gibt es Rechnungen doppelt.
"""
import time
from datetime import datetime

import httpx

from .base import Connector, NItem, NOrder, parse_dt

BASE = "https://api.billbee.io/api/v1"
# Billbee-Bestellstatus
SHIPPED = {4, 7, 9}          # versendet, abgeschlossen, archiviert
CANCELLED = {6, 8}           # gelöscht, storniert
STATE_NAMES = {1: "bestellt", 2: "bestätigt", 3: "bezahlt", 4: "versendet", 5: "Reklamation", 6: "gelöscht",
               7: "abgeschlossen", 8: "storniert", 9: "archiviert", 11: "Anfrage", 13: "Packen", 14: "angeboten",
               15: "Zahlungserinnerung", 16: "im Fulfillment"}


class BillbeeApi:
    def __init__(self, cred: dict, transport=None):
        self.cred, self.transport, self._last = cred, transport, 0.0

    def _client(self):
        return httpx.Client(timeout=120, transport=self.transport,
                            auth=(self.cred["benutzer"], self.cred["api_passwort"]),
                            headers={"X-Billbee-Api-Key": self.cred["api_key"], "Accept": "application/json"})

    def call(self, method: str, path: str, **kw) -> dict:
        for attempt in range(6):
            wait = 0.55 - (time.time() - self._last)  # max. 2 Anfragen/Sekunde
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            with self._client() as c:
                r = c.request(method, BASE + path, **kw)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(60, 2 ** attempt * 2))
                continue
            if r.status_code >= 400:  # Billbee nennt den Grund im Text – mit ausgeben
                raise RuntimeError(f"Billbee HTTP {r.status_code}: {r.text[:400]}")
            j = r.json()
            if isinstance(j, dict) and j.get("ErrorCode"):
                raise RuntimeError(f"Billbee: {j.get('ErrorMessage')} (Code {j.get('ErrorCode')})")
            return j
        r.raise_for_status()
        return {}

    def pages(self, path: str, params: dict, page_size: int = 250, progress=None):
        page = 1
        while True:
            j = self.call("GET", path, params={**params, "page": page, "pageSize": page_size})
            yield from j.get("Data") or []
            total = (j.get("Paging") or {}).get("TotalPages", 1) or 1
            if progress:
                progress(page, total)
            if page >= total:
                return
            page += 1


def _addr(a: dict) -> dict:
    a = a or {}
    name = " ".join(x for x in [a.get("FirstName"), a.get("LastName")] if x).strip()
    street = " ".join(x for x in [a.get("Street"), a.get("HouseNumber")] if x).strip()
    return {"ship_name": name, "ship_company": a.get("Company") or "", "ship_street": street,
            "ship_street2": " ".join(x for x in [a.get("NameAddition"), a.get("Line2")] if x).strip(),
            "ship_zip": a.get("Zip") or "", "ship_city": a.get("City") or "",
            "ship_country": (a.get("CountryISO2") or a.get("Country") or "DE")[:2].upper(),
            "ship_phone": a.get("Phone") or ""}


def to_norder(o: dict) -> NOrder:
    seller = o.get("Seller") or {}
    platform = seller.get("Platform") or ""
    state = int(o.get("State") or 0)
    items = []
    for it in o.get("OrderItems") or []:
        p = it.get("Product") or {}
        qty = int(float(it.get("Quantity") or 0)) or 1
        if it.get("IsCoupon"):
            continue
        items.append(NItem(sku=p.get("SKU") or it.get("InvoiceSKU") or "", title=p.get("Title") or "",
                           quantity=qty, unit_price=round(float(it.get("TotalPrice") or 0) / qty, 2),
                           external_item_id=str(it.get("BillbeeId") or "")))
    ship = o.get("ShippingAddress") or {}
    inv = o.get("InvoiceAddress") or {}
    buyer_name = " ".join(x for x in [inv.get("FirstName"), inv.get("LastName")] if x).strip()
    n = NOrder(external_id=str(o.get("OrderNumber") or o.get("BillBeeOrderId")),
               order_date=parse_dt(o["CreatedAt"]) if o.get("CreatedAt") else datetime.utcnow(),
               channel_status=f"{platform} · {seller.get('BillbeeShopName') or ''} · {STATE_NAMES.get(state, state)}"[:50],
               total=float(o.get("TotalCost") or 0), currency=o.get("Currency") or "EUR",
               buyer_name=buyer_name, buyer_email=(ship.get("Email") or inv.get("Email") or "")[:200],
               cancelled=state in CANCELLED, shipped=state in SHIPPED,
               fulfilled_by_channel="fba" in str(o.get("Tags") or "").lower(),
               items=items, raw={"billbee_id": o.get("BillBeeOrderId"), "platform": platform,
                                 "shop": seller.get("BillbeeShopName"), "state": state,
                                 "invoice": f"{o.get('InvoiceNumberPrefix') or ''}{o.get('InvoiceNumber') or ''}"
                                            f"{o.get('InvoiceNumberPostfix') or ''}"})
    for k, v in _addr(ship).items():
        setattr(n, k, v)
    return n


class BillbeeConnector(Connector):
    channel = "billbee"
    title = "Billbee (Übergang)"
    fields = [("api_key", "API-Schlüssel (vom Billbee-Support)", "secret"), ("benutzer", "Billbee-Benutzer (E-Mail)", "text"),
              ("api_passwort", "API-Passwort (Billbee → Einstellungen → API)", "secret"),
              ("ohne_kanaele", "Diese Kanäle NICHT über Billbee holen, weil direkt angebunden (z. B. Shopware, Temu)", "text")]
    help = ("Holt Bestellungen aller Kanäle, die noch in Billbee hängen. Im Parallelbetrieb für dieses Konto "
            "„Rechnungen erstellen“ ausschalten – Billbee schreibt die Rechnungen. Archiv und Artikel-Übernahme: "
            "siehe Anleitung (billbee-archiv, billbee-artikel).")

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        api = BillbeeApi(self.cred, getattr(self, "transport", None))
        skip = [x.strip().lower() for x in str(self.cred.get("ohne_kanaele") or "").split(",") if x.strip()]
        out = []
        for o in api.pages("/orders", {"modifiedAtMin": since.strftime("%Y-%m-%dT%H:%M:%S")}):
            seller = o.get("Seller") or {}
            name = f"{seller.get('Platform') or ''} {seller.get('BillbeeShopName') or ''}".lower()
            if any(s in name for s in skip):
                continue  # kommt direkt über die eigene Anbindung – sonst doppelt
            out.append(to_norder(o))
        return out
