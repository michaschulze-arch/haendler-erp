"""eBay Sell Fulfillment API.

Benötigt: client_id, client_secret (eBay Developer Program, Produktions-Keys)
und refresh_token des Verkäuferkontos (Scope sell.fulfillment).
"""
import base64
from datetime import datetime, timezone

import httpx

from .base import Connector, NItem, NOrder, parse_dt

TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
ORDERS_URL = "https://api.ebay.com/sell/fulfillment/v1/order"
SCOPE = "https://api.ebay.com/oauth/api_scope/sell.fulfillment"


class EbayConnector(Connector):
    channel = "ebay"
    title = "eBay"
    fields = [("client_id", "App-ID (Client-ID)", "text"), ("client_secret", "Cert-ID (Client-Secret)", "secret"),
              ("refresh_token", "User-Refresh-Token (v^1.1#…)", "secret")]
    help = ("developer.ebay.com → Konto anlegen → Application Keys → <b>Production</b>-Keyset (App-ID, Cert-ID) → "
            "„User Tokens“ → „Sign in to Production“ mit Ihrem Verkäuferkonto → OAuth Refresh-Token kopieren (18 Monate gültig).")

    def _token(self, client, scope: str = SCOPE) -> str:
        basic = base64.b64encode(f"{self.cred['client_id']}:{self.cred['client_secret']}".encode()).decode()
        r = client.post(TOKEN_URL, headers={"Authorization": f"Basic {basic}"}, data={
            "grant_type": "refresh_token", "refresh_token": self.cred["refresh_token"], "scope": scope})
        r.raise_for_status()
        return r.json()["access_token"]

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        result = []
        with httpx.Client(timeout=60) as client:
            headers = {"Authorization": f"Bearer {self._token(client)}"}
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            flt = f"lastmodifieddate:[{since.strftime('%Y-%m-%dT%H:%M:%S.000Z')}..{now}]"
            url, params = ORDERS_URL, {"filter": flt, "limit": 200}
            while url:
                r = client.get(url, headers=headers, params=params)
                r.raise_for_status()
                data = r.json()
                for o in data.get("orders", []):
                    steps = o.get("fulfillmentStartInstructions") or [{}]
                    ship_to = (steps[0].get("shippingStep") or {}).get("shipTo") or {}
                    ca = ship_to.get("contactAddress") or {}
                    tot = (o.get("pricingSummary") or {}).get("total") or {}
                    result.append(NOrder(
                        external_id=o["orderId"],
                        order_date=parse_dt(o["creationDate"]),
                        channel_status=f"{o.get('orderPaymentStatus','')}/{o.get('orderFulfillmentStatus','')}",
                        total=float(tot.get("value", 0)), currency=tot.get("currency", "EUR"),
                        buyer_name=ship_to.get("fullName", ""),
                        buyer_email=ship_to.get("email", ""),
                        ship_name=ship_to.get("fullName", ""), ship_company=ca.get("companyName", ""),
                        ship_street=ca.get("addressLine1", ""), ship_street2=ca.get("addressLine2", ""),
                        ship_zip=ca.get("postalCode", ""), ship_city=ca.get("city", ""),
                        ship_country=ca.get("countryCode", "DE"),
                        ship_phone=(ship_to.get("primaryPhone") or {}).get("phoneNumber", ""),
                        cancelled=(o.get("cancelStatus") or {}).get("cancelState") == "CANCELED",
                        shipped=o.get("orderFulfillmentStatus") == "FULFILLED",
                        items=[NItem(sku=li.get("sku", ""), title=li.get("title", ""),
                                     external_item_id=li.get("lineItemId", ""),
                                     quantity=int(li.get("quantity", 1)),
                                     unit_price=round(float((li.get("lineItemCost") or {}).get("value", 0))
                                                      / max(int(li.get("quantity", 1)), 1), 2))
                               for li in o.get("lineItems", [])],
                        raw=o,
                    ))
                url, params = data.get("next"), None
        return result

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        with httpx.Client(timeout=60) as client:
            r = client.post(f"{ORDERS_URL}/{order.external_id}/shipping_fulfillment",
                            headers={"Authorization": f"Bearer {self._token(client)}"},
                            json={"lineItems": [{"lineItemId": i.external_item_id, "quantity": i.quantity}
                                                for i in order.items if i.external_item_id],
                                  "shippedDate": ship_date.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                  "shippingCarrierCode": carrier,
                                  "trackingNumber": tracking_number})
            if r.status_code >= 300:
                raise RuntimeError(f"eBay HTTP {r.status_code}: {r.text[:500]}")

    def push_stock(self, quantities, listings):
        """Bestand über die Trading API (ReviseInventoryStatus, je 4 SKUs).
        Voraussetzung: die eBay-Angebote sind mit SKU angelegt (Bestandsführung nach SKU)."""
        from xml.sax.saxutils import escape
        import re as _re
        res = {}
        with httpx.Client(timeout=60) as client:
            token = self._token(client, "https://api.ebay.com/oauth/api_scope")
            skus = list(quantities.items())
            for i in range(0, len(skus), 4):
                chunk = skus[i:i + 4]
                body = ('<?xml version="1.0" encoding="utf-8"?>'
                        '<ReviseInventoryStatusRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
                        + "".join(f"<InventoryStatus><SKU>{escape(s)}</SKU><Quantity>{int(q)}</Quantity></InventoryStatus>"
                                  for s, q in chunk) + "</ReviseInventoryStatusRequest>")
                r = client.post("https://api.ebay.com/ws/api.dll", content=body.encode(), headers={
                    "X-EBAY-API-CALL-NAME": "ReviseInventoryStatus", "X-EBAY-API-SITEID": str(self.cred.get("site_id", 77)),
                    "X-EBAY-API-COMPATIBILITY-LEVEL": "1193", "X-EBAY-API-IAF-TOKEN": token,
                    "Content-Type": "text/xml"})
                ack = (_re.search(r"<Ack>(\w+)</Ack>", r.text) or [None, "Failure"])[1]
                errs = _re.findall(r"<LongMessage>(.*?)</LongMessage>", r.text)
                for s, _ in chunk:
                    res[s] = None if ack in ("Success", "Warning") else f"eBay: {' | '.join(errs) or r.text[:200]}"
        return res
