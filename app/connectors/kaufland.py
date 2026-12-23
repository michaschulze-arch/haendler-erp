"""Kaufland Marketplace – Seller API v2 (https://sellerapi.kaufland.com).

Jede Anfrage wird mit HMAC-SHA256 über Methode, volle Adresse, Inhalt und Zeitstempel unterschrieben.
Benötigt: client_key, secret_key (Seller Portal → Einstellungen → API). Optional: storefronts (z. B. "de,at").
"""
import base64
import hashlib
import hmac
import json
import time
from datetime import datetime
from urllib.parse import quote, urlencode

import httpx

from .base import Connector, NItem, NOrder, iso, parse_dt

BASE = "https://sellerapi.kaufland.com/v2"
OPEN, SENT = {"need_to_be_sent"}, {"sent", "sent_and_autopaid", "received", "returned", "returned_paid"}


def sign(method: str, url: str, body: str, timestamp: int, secret: str) -> str:
    return hmac.new(secret.encode(), "\n".join([method, url, body, str(timestamp)]).encode(), hashlib.sha256).hexdigest()


class KauflandConnector(Connector):
    channel = "kaufland"
    title = "Kaufland"
    fields = [("client_key", "Client Key", "text"), ("secret_key", "Secret Key", "secret"),
              ("storefronts", "Länder, mit Komma (Standard: de)", "text")]
    help = "Kaufland Seller Portal → Einstellungen → <b>API</b> → Client Key und Secret Key erzeugen."

    def __init__(self, credentials, client: httpx.Client | None = None):
        super().__init__(credentials)
        self.client = client or httpx.Client(timeout=60)

    def _storefronts(self) -> list[str]:
        return [x.strip() for x in (self.cred.get("storefronts") or "de").split(",") if x.strip()]

    def _req(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        url = f"{BASE}{path}" + (f"?{urlencode(params)}" if params else "")
        text = json.dumps(body) if body is not None else ""
        for attempt in range(5):
            ts = int(time.time())
            headers = {"Accept": "application/json", "User-Agent": "Inhouse_development",
                       "Shop-Client-Key": self.cred["client_key"], "Shop-Timestamp": str(ts),
                       "Shop-Signature": sign(method, url, text, ts, self.cred["secret_key"])}
            if body is not None:
                headers["Content-Type"] = "application/json"
            r = self.client.request(method, url, headers=headers, content=text or None)
            if r.status_code != 429:
                break
            time.sleep(2 ** attempt)
        if r.status_code >= 300:
            raise RuntimeError(f"Kaufland HTTP {r.status_code}: {r.text[:400]}")
        return r.json() if r.content else {}

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        ids: dict[str, None] = {}
        for storefront in self._storefronts():
            offset = 0
            while True:
                data = self._req("GET", "/order-units", {"storefront": storefront, "ts_updated_from_iso": iso(since),
                                                         "limit": 30, "offset": offset})
                units = data.get("data") or []
                ids.update({u["id_order"]: None for u in units})
                offset += len(units)
                if not units or offset >= (data.get("pagination") or {}).get("total", 0):
                    break
        result = []
        for oid in ids:  # immer die ganze Bestellung laden, nicht nur die geänderten Positionen
            o = self._req("GET", f"/orders/{quote(oid, safe='')}")["data"]
            units = o.get("order_units") or []
            live = [u for u in units if u["status"] in OPEN | SENT]
            cancelled = bool(units) and all(u["status"] == "cancelled" for u in units)
            if not live and not cancelled:
                continue  # noch nicht zum Versand freigegeben
            a = o.get("shipping_address") or (units[0].get("shipping_address") or {})
            name = f"{a.get('first_name') or ''} {a.get('last_name') or ''}".strip()
            buyer = o.get("buyer") or units[0].get("buyer") or {}
            use = live or units
            result.append(NOrder(
                external_id=oid, order_date=parse_dt(o["ts_created_iso"]),
                channel_status=",".join(sorted({u["status"] for u in units})),
                total=sum((u.get("price") or 0) + (u.get("shipping_rate") or 0) for u in use) / 100,
                currency=units[0].get("currency") or "EUR", buyer_name=name, buyer_email=buyer.get("email") or "",
                ship_name=name, ship_company=a.get("company_name") or "",
                ship_street=f"{a.get('street') or ''} {a.get('house_number') or ''}".strip(),
                ship_street2=a.get("additional_field") or "", ship_zip=a.get("postcode") or "",
                ship_city=a.get("city") or "", ship_country=(a.get("country") or "DE").upper(),
                ship_phone=a.get("phone") or "",
                fulfilled_by_channel=o.get("fulfillment_type") == "fulfilled_by_kaufland",
                cancelled=cancelled, shipped=bool(live) and all(u["status"] in SENT for u in live),
                items=[NItem(sku=u.get("id_offer") or "", title=(u.get("product") or {}).get("title") or u.get("id_offer") or "",
                             quantity=1, unit_price=(u.get("price") or 0) / 100,
                             external_item_id=str(u["id_order_unit"])) for u in use],
                raw={"storefront": o.get("storefront")}))
        return result

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        units = self._req("GET", f"/orders/{quote(order.external_id, safe='')}")["data"]["order_units"]
        for u in units:
            if u["status"] == "need_to_be_sent":  # schon gemeldete Positionen überspringen
                self._req("PATCH", f"/order-units/{u['id_order_unit']}/send",
                          body={"tracking_numbers": tracking_number, "carrier_code": carrier})

    def upload_invoice(self, order, invoice_number, pdf: bytes, is_correction: bool, total: str, vat: str):
        self._req("POST", f"/order-invoices/{quote(order.external_id, safe='')}",
                  body={"original_name": f"{invoice_number}.pdf", "mime_type": "application/pdf",
                        "data": base64.b64encode(pdf).decode()})

    def push_stock(self, quantities, listings):
        res = {}
        for sku, qty in quantities.items():
            try:
                found = False
                for storefront in self._storefronts():
                    for u in self._req("GET", "/units", {"storefront": storefront, "id_offer": sku}).get("data") or []:
                        self._req("PATCH", f"/units/{u['id_unit']}", {"storefront": storefront}, {"amount": int(qty)})
                        found = True
                res[sku] = None if found else "Kaufland: Angebot nicht gefunden"
            except RuntimeError as e:
                res[sku] = str(e)
        return res
