"""ABOUT YOU Seller Center API (https://partner.aboutyou.com/api/v1/docs).

Benötigt: api_key (Form „prefix.secret“). Preise kommen in Cent.
About You verlangt bei jeder Versandmeldung auch die Retouren-Sendungsnummer: Sie wird aus der Notiz der
Bestellung gelesen („Retoure: 00340…“). Rechnungen stellt die Software hier nicht zu (die API nimmt keine an).
"""
import re
import time
from datetime import datetime, timedelta

import httpx

from .base import Connector, NItem, NOrder, iso, parse_dt

BASE = "https://partner.aboutyou.com/api/v1"


class AboutYouConnector(Connector):
    channel = "aboutyou"
    title = "About You"
    fields = [("api_key", "API-Schlüssel (prefix.secret)", "secret"),
              ("carrier_key", "Versanddienst-Schlüssel (leer = DHL des Lieferlandes)", "text")]
    help = "ABOUT YOU Seller Center → API-Schlüssel erzeugen. Falls IP-Bereiche hinterlegt werden: die Server-IP eintragen."

    def __init__(self, credentials, client: httpx.Client | None = None):
        super().__init__(credentials)
        self.client = client or httpx.Client(timeout=60)

    def _req(self, method: str, path: str, **kw):
        for attempt in range(5):
            r = self.client.request(method, f"{BASE}{path}", headers={"X-API-Key": self.cred["api_key"]}, **kw)
            if r.status_code != 429:
                break
            time.sleep(2 ** attempt)
        if r.status_code >= 300:
            raise RuntimeError(f"About You HTTP {r.status_code}: {r.text[:400]}")
        return r.json()

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        # Der Filter gilt für das Bestelldatum – 30 Tage zurück, damit auch Stornos ankommen.
        params = {"orders_from": iso(since - timedelta(days=30)), "per_page": 100}
        rows = []
        while True:
            data = self._req("GET", "/orders/", params=params)
            rows += data["items"]
            cursor = (data.get("pagination") or {}).get("next_cursor")
            if not cursor or not data["items"]:
                break
            params["cursor"] = cursor
        out = []
        for o in rows:
            items = [i for i in o["order_items"] if i["status"] != "cancelled"] or o["order_items"]
            name = f"{o.get('shipping_recipient_first_name') or ''} {o.get('shipping_recipient_last_name') or ''}".strip()
            extra = [o.get("shipping_additional"), o.get("shipping_collection_point_description"),
                     o.get("shipping_collection_point_key")]
            out.append(NOrder(
                external_id=o["order_number"], order_date=parse_dt(o["created_at"]), channel_status=o["status"],
                total=(o.get("cost_with_tax") or 0) / 100, currency=o.get("currency_code") or "EUR",
                buyer_name=name, buyer_email=o.get("customer_email") or "", ship_name=name,
                ship_street=o.get("shipping_street") or "", ship_street2=" ".join(x for x in extra if x),
                ship_zip=o.get("shipping_zip_code") or "", ship_city=o.get("shipping_city") or "",
                ship_country=(o.get("shipping_country_code") or "DE").upper()[:2], ship_phone=o.get("customer_phone") or "",
                fulfilled_by_channel=o.get("fulfillment_type") == "fulfillment_by_marketplace",
                cancelled=o["status"] == "cancelled", shipped=o["status"] in ("shipped", "returned"),
                items=[NItem(sku=i.get("sku") or "", title=i.get("sku") or "", quantity=1,
                             unit_price=(i.get("price_with_tax") or 0) / 100, external_item_id=str(i.get("id") or ""))
                       for i in items], raw={}))
        return out

    def _carrier(self, country: str) -> str:
        if self.cred.get("carrier_key"):
            return self.cred["carrier_key"]
        items = self._req("GET", "/orders/carriers/", params={"per_page": 100})["items"]
        for c in items:
            if "dhl" in c["carrier_name"].lower() and c["country_code"].upper() == country.upper():
                return c["key"]
        raise RuntimeError(f"About You: kein DHL-Versanddienst für {country} – Schlüssel beim Konto eintragen")

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        found = self._req("GET", "/orders/", params={"order_number": order.external_id})["items"]
        if not found:
            raise RuntimeError(f"About You: Bestellung {order.external_id} nicht gefunden")
        ids = [i["id"] for i in found[0]["order_items"] if i["status"] == "open"]
        if not ids:
            return  # schon als versendet gemeldet
        m = re.search(r"retoure\s*:\s*([A-Za-z0-9]{8,})", order.note or "", re.I)
        own = ((order.raw or {}).get("retoure") or {}).get("nummer")
        if not m and not own:
            raise RuntimeError("About You verlangt die Retouren-Sendungsnummer: in der Bestellung als Notiz "
                               "„Retoure: <Nummer>“ speichern")
        batch = self._req("POST", "/orders/ship", json={"items": [{
            "order_items": ids, "carrier_key": self._carrier(order.ship_country),
            "shipment_tracking_key": tracking_number, "return_tracking_key": m.group(1) if m else own}]})["batchRequestId"]
        for _ in range(5):
            res = self._req("GET", "/results/ship-orders", params={"batch_request_id": batch})
            if res["status"] == "completed" and all(i["success"] for i in res["items"]):
                return
            if res["status"] in ("completed", "failed"):
                raise RuntimeError(f"About You: {[i.get('errors') for i in res['items']]}")
            time.sleep(2)
        raise RuntimeError("About You verarbeitet die Meldung noch – wird beim nächsten Abruf geprüft")

    def push_stock(self, quantities, listings):
        pairs = [{"sku": k, "quantity": int(v)} for k, v in quantities.items()]
        res = {}
        for n in range(0, len(pairs), 500):
            chunk = pairs[n:n + 500]
            try:
                self._req("PUT", "/products/stocks", json={"items": chunk})
                res.update({p["sku"]: None for p in chunk})
            except RuntimeError as e:
                res.update({p["sku"]: str(e) for p in chunk})
        return res
