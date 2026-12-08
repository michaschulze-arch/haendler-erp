"""OTTO Market API (Bestellungen v4).

ACHTUNG: Die Anmeldung bei OTTO wurde in den letzten Jahren umgestellt.
Dieser Teil ist nach der öffentlichen Doku gebaut, aber noch nicht mit
echtem Zugang getestet. Zugangsdaten im OTTO-Partner-Portal anlegen und
beim ersten Test die Fehlermeldung im Abruf-Protokoll prüfen.

Benötigt: client_id, client_secret  (OAuth2 client_credentials)
"""
from datetime import datetime

import httpx

from .base import Connector, NItem, NOrder, iso, parse_dt

BASE = "https://api.otto.market"
COUNTRY = {"DEU": "DE", "AUT": "AT", "DE": "DE", "AT": "AT"}  # OTTO liefert ISO-3


class OttoConnector(Connector):
    channel = "otto"
    title = "OTTO Market"
    fields = [("client_id", "Client-ID", "text"), ("client_secret", "Client-Secret", "secret")]
    help = "OTTO-Partner-Portal → Schnittstellen / API → Zugangsdaten anlegen. (Noch nicht mit echtem Zugang getestet – Fehlermeldung bitte schicken.)"

    def _token(self, client, scope: str | None = None) -> str:
        r = client.post(f"{BASE}/v1/token", data={
            "grant_type": "client_credentials",
            "client_id": self.cred["client_id"],
            "client_secret": self.cred["client_secret"],
            "scope": scope or self.cred.get("scope", "orders"),
        })
        r.raise_for_status()
        return r.json()["access_token"]

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        result = []
        with httpx.Client(timeout=60) as client:
            headers = {"Authorization": f"Bearer {self._token(client)}"}
            url = f"{BASE}/v4/orders"
            params = {"fromOrderDate": since.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 128}
            while url:
                r = client.get(url, headers=headers, params=params)
                r.raise_for_status()
                data = r.json()
                for o in data.get("resources", []):
                    a = o.get("deliveryAddress") or {}
                    positions = o.get("positionItems", [])
                    # OTTO liefert eine Zeile pro Stück -> nach SKU zusammenfassen
                    grouped: dict[str, NItem] = {}
                    total = 0.0
                    for p in positions:
                        if p.get("fulfillmentStatus") == "CANCELLED_BY_PARTNER":
                            continue
                        prod = p.get("product") or {}
                        price = float((p.get("itemValueGrossPrice") or {}).get("amount", 0))
                        total += price
                        sku = prod.get("sku", "")
                        if sku in grouped:
                            grouped[sku].quantity += 1
                            grouped[sku].external_item_id += "," + p.get("positionItemId", "")
                        else:
                            grouped[sku] = NItem(sku=sku, title=prod.get("productTitle", ""),
                                                 quantity=1, unit_price=price,
                                                 external_item_id=p.get("positionItemId", ""))
                    statuses = {p.get("fulfillmentStatus") for p in positions}
                    result.append(NOrder(
                        external_id=o.get("orderNumber") or o["salesOrderId"],
                        order_date=parse_dt(o["orderDate"]),
                        channel_status=",".join(sorted(s for s in statuses if s)),
                        total=round(total, 2),
                        buyer_name=f"{a.get('firstName','')} {a.get('lastName','')}".strip(),
                        ship_name=f"{a.get('firstName','')} {a.get('lastName','')}".strip(),
                        ship_company=a.get("addition", "") or "",
                        ship_street=f"{a.get('street','')} {a.get('houseNumber','')}".strip(),
                        ship_zip=a.get("zipCode", ""), ship_city=a.get("city", ""),
                        ship_country=COUNTRY.get(a.get("countryCode") or "DEU", "DE"),
                        shipped=bool(statuses) and statuses <= {"SENT", "RETURNED", "CANCELLED_BY_PARTNER",
                                                                "CANCELLED_BY_MARKETPLACE"} and "SENT" in statuses,
                        cancelled=bool(statuses) and statuses <= {"CANCELLED_BY_PARTNER", "CANCELLED_BY_MARKETPLACE"},
                        items=list(grouped.values()), raw=o,
                    ))
                nxt = next((l["href"] for l in data.get("links", []) if l.get("rel") == "next"), None)
                url, params = (BASE + nxt if nxt and nxt.startswith("/") else nxt), None
        return result

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        sales_order_id = order.raw.get("salesOrderId")
        positions = [pid for i in order.items for pid in i.external_item_id.split(",") if pid]
        body = {
            "trackingKey": {"carrier": carrier, "trackingNumber": tracking_number},
            "shipDate": iso(ship_date),
            "shipFromAddress": {"city": ship_from.get("city", ""),
                                "countryCode": ship_from.get("country", "DEU"),
                                "zipCode": ship_from.get("postalCode", "")},
            "positionItems": [{"positionItemId": p, "salesOrderId": sales_order_id} for p in positions],
        }
        with httpx.Client(timeout=60) as client:
            r = client.post(f"{BASE}/v1/shipments",
                            headers={"Authorization": f"Bearer {self._token(client)}"}, json=body)
            if r.status_code >= 300:
                raise RuntimeError(f"OTTO HTTP {r.status_code}: {r.text[:500]}")

    def push_stock(self, quantities, listings):
        """Bestand über die OTTO Availability-API (noch nicht mit echtem Zugang getestet)."""
        from datetime import datetime, timezone
        res = {}
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        items = list(quantities.items())
        with httpx.Client(timeout=60) as client:
            headers = {"Authorization": f"Bearer {self._token(client, 'availability')}"}
            for i in range(0, len(items), 200):
                chunk = items[i:i + 200]
                r = client.post(f"{BASE}/v1/availability/quantities", headers=headers,
                                json=[{"lastModified": now, "quantity": int(q), "sku": s} for s, q in chunk])
                for s, _ in chunk:
                    res[s] = None if r.status_code < 300 else f"OTTO HTTP {r.status_code}: {r.text[:200]}"
        return res
