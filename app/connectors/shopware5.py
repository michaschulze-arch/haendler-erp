"""Shopware 5 (z. B. sockenshoppen.de) über die Shopware-5-REST-API.

Zugang im Shopware-Backend: Einstellungen → Benutzerverwaltung → Benutzer (z. B. „erp“) anlegen oder
bearbeiten → Haken „API-Zugang“ → API-Schlüssel kopieren. Rechte der Rolle: Bestellungen und Artikel.

Benötigt: url (z. B. https://www.sockenshoppen.de), user, api_key.
Optional: ship_status (Status-ID nach dem Versand, Standard 7 = komplett ausgeliefert),
          only_paid (ja/nein, Standard ja: Vorkasse erst nach Zahlungseingang übernehmen).
"""
from datetime import datetime, timedelta

import httpx

from .base import Connector, NItem, NOrder

# Shopware 5: Bestellstatus
STATUS = {-1: "Abgebrochen", 0: "Offen", 1: "In Bearbeitung", 2: "Komplett abgeschlossen", 3: "Teilweise abgeschlossen",
          4: "Storniert", 5: "Zur Lieferung bereit", 6: "Teilweise ausgeliefert", 7: "Komplett ausgeliefert",
          8: "Klärung notwendig"}
PAID = {11, 12}          # teilweise / komplett bezahlt
UNPAID_OK = {"invoice", "cash", "prepayment_paid"}  # Rechnung/Nachnahme: Versand vor Zahlung üblich
CANCELLED = {-1, 4}
SHIPPED = {2, 3, 6, 7}


class Shopware5Connector(Connector):
    channel = "shopware5"
    title = "Shopware 5"
    fields = [("url", "Shop-Adresse (https://…)", "text"), ("user", "API-Benutzer", "text"),
              ("api_key", "API-Schlüssel", "secret"),
              ("ship_status", "Status nach Versand (Standard 7 = komplett ausgeliefert)", "text"),
              ("only_paid", "Vorkasse erst nach Zahlungseingang (ja/nein)", "text")]
    help = ("Shopware-Backend → Einstellungen → Benutzerverwaltung → Benutzer wählen oder neu anlegen → "
            "„API-Zugang“ anhaken → API-Schlüssel kopieren. Die Rolle braucht Rechte für Bestellungen und Artikel.")

    def __init__(self, credentials: dict, client: httpx.Client | None = None):
        super().__init__(credentials)
        self._client = client

    def _c(self) -> httpx.Client:
        if self._client:
            return self._client
        base = self.cred["url"].rstrip("/")
        if not base.endswith("/api"):
            base += "/api"
        # Shopware 5 verlangt HTTP-Digest, Basic geht je nach Server auch
        self._client = httpx.Client(base_url=base, timeout=60,
                                    auth=httpx.DigestAuth(self.cred["user"], self.cred["api_key"]))
        return self._client

    def _get(self, path, params=None):
        r = self._c().get(path, params=params)
        if r.status_code >= 300:
            raise RuntimeError(f"Shopware HTTP {r.status_code}: {r.text[:300]}")
        d = r.json()
        if d.get("success") is False:
            raise RuntimeError(f"Shopware: {d.get('message')}")
        return d

    def _put(self, path, body):
        r = self._c().put(path, json=body)
        if r.status_code >= 300:
            raise RuntimeError(f"Shopware HTTP {r.status_code}: {r.text[:300]}")
        d = r.json() if r.content else {}
        if d.get("success") is False:
            raise RuntimeError(f"Shopware: {d.get('message')}")
        return d

    # ---------- Bestellungen ----------
    def fetch_orders(self, since: datetime) -> list[NOrder]:
        # Shopware 5 hat kein „geändert seit“ in der Bestell-API: Bestellungen der letzten 7 Tage holen,
        # das ERP erkennt bekannte Bestellungen selbst und aktualisiert nur den Status.
        start = (since - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        result, offset = [], 0
        while True:
            d = self._get("/orders", {"limit": 100, "start": offset, "sort[0][property]": "orderTime",
                                      "sort[0][direction]": "ASC", "filter[0][property]": "orderTime",
                                      "filter[0][expression]": ">=", "filter[0][value]": start})
            rows = d.get("data") or []
            for row in rows:
                full = self._get(f"/orders/{row['id']}").get("data") or row
                n = self._to_order(full)
                if n:
                    result.append(n)
            offset += len(rows)
            if len(rows) < 100 or offset >= int(d.get("total") or 0):
                break
        return result

    def _to_order(self, o: dict) -> NOrder | None:
        status = int(o.get("orderStatusId", (o.get("orderStatus") or {}).get("id", 0)) or 0)
        pay_status = int(o.get("paymentStatusId", (o.get("paymentStatus") or {}).get("id", 0)) or 0)
        pay_name = ((o.get("payment") or {}).get("name") or "").lower()
        only_paid = str(self.cred.get("only_paid", "ja")).strip().lower() not in ("nein", "no", "0", "false")
        if only_paid and status not in CANCELLED | SHIPPED and pay_status not in PAID and pay_name not in UNPAID_OK:
            return None  # noch nicht bezahlt – kommt beim nächsten Abruf, sobald der Zahlungseingang gebucht ist
        sh = o.get("shipping") or o.get("billing") or {}
        bi = o.get("billing") or sh
        items = []
        for d in o.get("details") or []:
            mode = int(d.get("mode") or 0)  # 0 Artikel, 2 Gutschein, 3 Rabatt, 4 Zuschlag
            price = float(d.get("price") or 0)
            if mode != 0 and price == 0:
                continue
            items.append(NItem(sku=d.get("articleNumber") or "", title=d.get("articleName") or "",
                               quantity=int(d.get("quantity") or 0), unit_price=price,
                               external_item_id=str(d.get("id") or "")))
        if float(o.get("invoiceShipping") or 0):
            items.append(NItem(sku="", title="Versandkosten", quantity=1, unit_price=float(o["invoiceShipping"])))
        country = (sh.get("country") or {}).get("iso") or (bi.get("country") or {}).get("iso") or "DE"
        name = f"{sh.get('firstName', '')} {sh.get('lastName', '')}".strip()
        return NOrder(
            external_id=str(o.get("number") or o["id"]),
            order_date=_dt(o.get("orderTime")),
            channel_status=STATUS.get(status, str(status)),
            total=round(float(o.get("invoiceAmount") or 0), 2),
            currency=o.get("currency") or "EUR",
            buyer_name=f"{bi.get('firstName', '')} {bi.get('lastName', '')}".strip(),
            buyer_email=(o.get("customer") or {}).get("email") or "",
            ship_name=name, ship_company=sh.get("company") or "",
            ship_street=sh.get("street") or "", ship_street2=sh.get("additionalAddressLine1") or "",
            ship_zip=sh.get("zipCode") or "", ship_city=sh.get("city") or "", ship_country=country,
            ship_phone=sh.get("phone") or bi.get("phone") or "",
            cancelled=status in CANCELLED, shipped=status in SHIPPED,
            items=items, raw={"id": o.get("id"), "number": o.get("number"), "payment": o.get("payment"),
                              "orderStatusId": status, "paymentStatusId": pay_status})

    # ---------- Versand melden ----------
    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        oid = (order.raw or {}).get("id")
        if not oid:
            raise RuntimeError("Shopware-ID der Bestellung fehlt")
        self._put(f"/orders/{oid}", {"orderStatusId": int(self.cred.get("ship_status") or 7),
                                     "trackingCode": tracking_number})

    # ---------- Bestand ----------
    def push_stock(self, quantities, listings):
        res = {}
        for sku, qty in quantities.items():
            try:
                self._put(f"/variants/{sku}?useNumberAsId=true", {"inStock": max(0, int(qty))})
                res[sku] = None
            except Exception as e:  # noqa: BLE001
                res[sku] = str(e)[:300]
        return res


def _dt(v) -> datetime:
    if not v:
        return datetime.utcnow()
    from datetime import timezone
    dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if dt.tzinfo:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt
