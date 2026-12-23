"""JTL-Wawi über die lokale JTL-Wawi API (OnPremise, Anmeldung mit „Wawi <API-Schlüssel>“).

Die API läuft auf dem Windows-Rechner der JTL-Wawi; der ERP-Server muss ihn sicher erreichen (VPN).
API-Schlüssel holen: in JTL-Wawi Admin → App-Registrierung starten, dann
    python -m app.cli jtl-registrieren --url http://<rechner>:<port>
JTL-Shop-Bestellungen laufen über die JTL-Wawi und kommen damit auch hier an.
Benötigt: url, api_key, challenge. Optional: sales_channels (Verkaufskanal-IDs mit Komma, sonst alle).
"""
import base64
import io
import time
from datetime import datetime, timedelta

import httpx

from .base import Connector, NItem, NOrder, iso, parse_dt

APP_ID, APP_VERSION, API_VERSION = "haendler-erp/1.0.0", "1.0.0", "2.0"
SCOPES = ["salesorders.read", "salesorders.write", "deliverynotes.read", "deliverynotes.write"]
ITEM, SHIPPING = 1, 2


def _icon() -> str:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "#1f5fa8").save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def register(url: str, challenge: str, wait: int = 300, client: httpx.Client | None = None, log=print) -> str:
    """App in JTL-Wawi anmelden; wartet, bis der Benutzer sie dort bestätigt. Gibt den API-Schlüssel zurück."""
    client = client or httpx.Client(timeout=30)
    base = url.rstrip("/") + "/api/eazybusiness/authentication"
    headers = {"api-version": API_VERSION, "x-challengecode": challenge}
    r = client.post(base, headers=headers, json={
        "appId": "haendler-erp", "displayName": "Händler-ERP", "description": "Bestellungen und Versand",
        "version": APP_VERSION, "providerName": "Eigenentwicklung", "providerWebsite": "https://localhost",
        "mandatoryApiScopes": SCOPES, "appIcon": _icon(), "registrationType": 0})
    if r.status_code >= 300:
        raise RuntimeError(f"JTL-Wawi HTTP {r.status_code}: {r.text[:300]}")
    rid = r.json()["registrationRequestId"]
    log("Anfrage gesendet – jetzt in JTL-Wawi bestätigen …")
    end = time.time() + wait
    while time.time() < end:
        g = client.get(f"{base}/{rid}", headers=headers)
        if g.status_code == 200:
            data = g.json()
            key = (data.get("token") or {}).get("apiKey")
            if key:
                return key
            if (data.get("requestStatusInfo") or {}).get("status") == 1:
                raise RuntimeError("Anmeldung in JTL-Wawi abgelehnt")
        time.sleep(3)
    raise RuntimeError("Keine Bestätigung in JTL-Wawi erhalten")


class JtlWawiConnector(Connector):
    channel = "jtlwawi"
    title = "JTL-Wawi (auch JTL-Shop)"
    fields = [("url", "Adresse der JTL-Wawi API (http://rechner:port)", "text"), ("api_key", "API-Schlüssel", "secret"),
              ("challenge", "Challenge-Code aus der Anmeldung", "text"),
              ("sales_channels", "Nur diese Verkaufskanal-IDs (leer = alle)", "text")]
    help = ("Braucht die kostenpflichtige bzw. Pilot-Lizenz „JTL-Wawi API“. In JTL-Wawi Admin → App-Registrierung "
            "starten, dann auf dem Server <code>python -m app.cli jtl-registrieren --url …</code>. "
            "<b>Achtung:</b> Kanäle, die hier direkt angebunden sind (Amazon, eBay …), nicht zusätzlich über "
            "JTL-Wawi abholen, sonst erscheinen Bestellungen doppelt.")

    def __init__(self, credentials, client: httpx.Client | None = None):
        super().__init__(credentials)
        self.client = client or httpx.Client(timeout=60)

    def _req(self, method: str, path: str, **kw):
        r = self.client.request(method, self.cred["url"].rstrip("/") + "/api/eazybusiness/" + path, headers={
            "Authorization": f"Wawi {self.cred['api_key']}", "api-version": API_VERSION, "x-appid": APP_ID,
            "x-appversion": APP_VERSION, "x-challengecode": self.cred.get("challenge", "")}, **kw)
        if r.status_code >= 300:
            raise RuntimeError(f"JTL-Wawi HTTP {r.status_code}: {r.text[:400]}")
        return r.json() if r.content else {}

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        channels = {x.strip() for x in (self.cred.get("sales_channels") or "").split(",") if x.strip()}
        out, page = [], 1
        while True:
            data = self._req("GET", "sales-orders", params={
                "pageNumber": page, "pageSize": 100, "salesOrderDateAfter": iso(since - timedelta(days=30))})
            for o in data["items"]:
                if channels and o.get("salesChannelId") not in channels:
                    continue
                if o.get("isPending"):
                    continue
                shipped = o.get("deliveryCompleteStatus") in (1, 2)
                lines = [] if shipped or o.get("isCancelled") else self._req("GET", f"sales-orders/{o['id']}/line-items")

                def a(name):
                    return o.get(f"shipmentAddress{name}") or ""

                name = f"{a('FirstName')} {a('LastName')}".strip()
                out.append(NOrder(
                    external_id=o["salesOrderNumber"], order_date=parse_dt(o["salesOrderDate"]),
                    channel_status=str(o.get("salesOrderStatus", "")), total=float(o.get("totalGrossAmount") or 0),
                    currency=o.get("currencyIso") or "EUR", buyer_name=name,
                    buyer_email=a("EmailAddress") or o.get("billingAddressEmailAddress") or "", ship_name=name,
                    ship_company=a("Company"), ship_street=a("Street"),
                    ship_street2=" ".join(x for x in [a("AdditionalAddressLine"), a("PostId")] if x),
                    ship_zip=a("PostalCode"), ship_city=a("City"), ship_country=(a("CountryIso") or "DE").upper()[:2],
                    ship_phone=a("PhoneNumber") or a("MobilePhoneNumber"),
                    cancelled=bool(o.get("isCancelled")), shipped=shipped,
                    items=[NItem(sku=i.get("sKU") or i.get("sku") or "", title=i.get("name") or "",
                                 quantity=int(i.get("quantity") or 0), unit_price=float(i.get("salesPriceGross") or 0),
                                 external_item_id=i.get("id") or "") for i in lines if i.get("type") == ITEM],
                    raw={"id": o["id"]}))
            if page * 100 >= data.get("totalItems", 0):
                return out
            page += 1

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        oid = order.raw["id"]
        notes = self._req("GET", f"sales-orders/{oid}/delivery-notes").get("items") or []
        if any(p.get("trackingID") == tracking_number for n in notes for p in n.get("packages") or []):
            return
        ids = [n["id"] for n in notes] or self._req("POST", f"sales-orders/{oid}/deliver")["deliveryNoteIds"]
        if not ids:
            raise RuntimeError("JTL-Wawi hat keinen Lieferschein angelegt (Bestand prüfen)")
        self._req("POST", f"delivery-notes/{ids[0]}/packages",
                  json=[{"shippedDate": iso(ship_date), "trackingID": tracking_number}])
