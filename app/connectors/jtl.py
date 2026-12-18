"""JTL-Wawi über die offizielle JTL-Wawi-API (REST, Version 2).

Zwei Wege, je nachdem wo die Wawi erreichbar ist:

* **Cloud** (empfohlen): Die Wawi ist mit der JTL-Cloud verbunden. Das ERP spricht mit
  https://api.jtl-cloud.com/erp, JTL leitet an die Wawi weiter – am Wawi-Rechner muss nichts
  freigegeben werden. Zugang: App im JTL-Partner-Portal (partner.jtl-cloud.com) anlegen →
  Client-ID und Client-Secret; dazu die Tenant-ID der Wawi.
* **Lokal**: Der JTL-Wawi-API-Server läuft auf dem Wawi-Rechner (Standard-Port 5883 bzw. 64110,
  Pfad /api/eazybusiness). Das ERP muss diese Adresse erreichen (z. B. Portfreigabe nur für die
  Server-IP oder VPN). Den API-Schlüssel holt `python -m app.cli jtl-anmelden --firma …`
  (Wawi → Admin → App-Registrierung bestätigen).

Was die Schnittstelle kann:
* Bestellungen (Aufträge) aus der Wawi abholen – alle Verkaufskanäle, die in JTL hängen.
  Kanäle, die das ERP schon direkt abholt, mit „ohne_kanaele“ ausschließen (sonst doppelt).
* Bestand an die Wawi melden (Lagerbuchung auf das angegebene Lager, nur die Differenz).
* Artikel aus der Wawi übernehmen: `python -m app.cli jtl-artikel --firma …`

Im Parallelbetrieb schreibt JTL die Rechnungen – für dieses Konto „Rechnungen erstellen“ ausschalten.
Die JTL-API hat keinen Filter „geändert seit“. Daher holen wir neue Aufträge über das Auftragsdatum
und Status-Änderungen über Versand- und Stornodatum.
"""
import time
from datetime import datetime, timedelta

import httpx

from .base import Connector, NItem, NOrder, parse_dt

CLOUD_BASE = "https://api.jtl-cloud.com/erp"
TOKEN_URL = "https://id.jtl-cloud.com/oauth/v2/token"
APP_ID = "HaendlerERP/1.0.0"
APP_VERSION = "1.0.0"
API_VERSION = "2.0"

# Positionsarten (lineItemType): 0 Freitext, 1 Artikel, 2 Versand, 3 Gutschein
LINE_SHIPPING, LINE_COUPON = 2, 3
# deliveryStatus: 0 storniert, 1 offen, 2/3 auf Lieferschein, 4 teilweise versendet,
# 5 komplett versendet, 6 gutgeschrieben, 7 abgeschlossen ohne Versand
SHIPPED = {5, 7}
STATUS_NAMES = {0: "storniert", 1: "offen", 2: "teilw. Lieferschein", 3: "Lieferschein", 4: "teilw. versendet",
                5: "versendet", 6: "gutgeschrieben", 7: "ohne Versand abgeschlossen"}


class JtlApi:
    def __init__(self, cred: dict, client: httpx.Client | None = None):
        self.cred = cred
        self.cloud = not str(cred.get("url") or "").strip()
        base = CLOUD_BASE if self.cloud else str(cred["url"]).strip().rstrip("/")
        self.client = client or httpx.Client(base_url=base, timeout=120)
        self._token, self._token_until = "", 0.0

    # --- Anmeldung -------------------------------------------------------------------------
    def _bearer(self) -> str:
        if self._token and time.time() < self._token_until - 300:
            return self._token
        r = self.client.post(TOKEN_URL, data={"grant_type": "client_credentials", "scope": "openid"},
                             auth=(self.cred["client_id"], self.cred["client_secret"]))
        if r.status_code >= 400:
            raise RuntimeError(f"JTL-Anmeldung fehlgeschlagen (HTTP {r.status_code}): {r.text[:300]}")
        j = r.json()
        self._token, self._token_until = j["access_token"], time.time() + int(j.get("expires_in") or 3600)
        return self._token

    def headers(self) -> dict:
        h = {"x-appid": APP_ID, "x-appversion": APP_VERSION, "api-version": API_VERSION,
             "Accept": "application/json"}
        if self.cloud:
            h["Authorization"] = f"Bearer {self._bearer()}"
            h["x-tenant-id"] = str(self.cred["tenant_id"]).strip()
        else:
            h["Authorization"] = f"Wawi {str(self.cred['api_key']).strip()}"
        if self.cred.get("firma_id"):
            h["x-companyid"] = str(self.cred["firma_id"]).strip()
        return h

    def call(self, method: str, path: str, **kw):
        for attempt in range(5):
            r = self.client.request(method, path, headers=self.headers(), **kw)
            if r.status_code == 401 and self.cloud and attempt == 0:
                self._token = ""  # Token abgelaufen – neu holen
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(30, 2 ** attempt))
                continue
            if r.status_code == 402:
                raise RuntimeError("JTL: keine Lizenz für die API oder App nicht freigegeben (HTTP 402)")
            if r.status_code == 404 and method == "GET":
                return None  # JTL meldet „nichts gefunden“ als 404
            if r.status_code >= 400:
                raise RuntimeError(f"JTL HTTP {r.status_code}: {r.text[:400]}")
            return r.json() if r.content else None
        raise RuntimeError(f"JTL HTTP {r.status_code}: {r.text[:300]}")

    def pages(self, path: str, params: dict | None = None, page_size: int = 100):
        page = 1
        while True:
            j = self.call("GET", path, params={**(params or {}), "pageNumber": page, "pageSize": page_size}) or {}
            yield from j.get("items") or []
            if not j.get("hasNextPage") or page >= (j.get("totalPages") or page):
                return
            page += 1

    # --- Artikel und Bestand ----------------------------------------------------------------
    def items_by_sku(self) -> dict[str, dict]:
        return {str(i.get("sKU") or "").strip(): i for i in self.pages("/v2/items") if i.get("sKU")}

    def stock_total(self, item_id: str, warehouse_id: str) -> float:
        return sum(float(s.get("quantityTotal") or 0) for s in
                   self.pages("/v2/stocks", {"itemId": item_id, "warehouseId": warehouse_id}))


def _ship_addr(o: dict) -> dict:
    g = lambda k: (o.get("shipmentAddress" + k) or "").strip()  # noqa: E731
    return {"ship_name": f"{g('FirstName')} {g('LastName')}".strip(), "ship_company": g("Company"),
            "ship_street": g("Street"), "ship_street2": g("AdditionalAddressLine"),
            "ship_zip": g("PostalCode"), "ship_city": g("City"),
            "ship_country": (g("CountryIso") or "DE")[:2].upper(),
            "ship_phone": g("PhoneNumber") or g("MobilePhoneNumber")}


def _gross(li: dict) -> float:
    if li.get("salesPriceGross") is not None:
        price = float(li["salesPriceGross"])
    else:
        price = float(li.get("salesPriceNet") or 0) * (1 + float(li.get("taxRate") or 0) / 100)
    return round(price * (1 - float(li.get("discount") or 0) / 100), 2)


def to_norder(o: dict, lines: list[dict]) -> NOrder:
    status = int(o.get("deliveryStatus") if o.get("deliveryStatus") is not None else 1)
    cancelled = bool(o.get("isCancelled")) or status == 0
    items = []
    for li in lines:
        kind = int(li.get("type") if li.get("type") is not None else li.get("lineItemType") or 1)
        if kind == LINE_COUPON:
            continue  # Gutscheine stecken in der Gesamtsumme
        qty = int(round(float(li.get("quantity") or 0))) or 1
        sku = "" if kind == LINE_SHIPPING else str(li.get("sKU") or "").strip()
        items.append(NItem(sku=sku, title=(li.get("name") or "")[:500], quantity=qty,
                           unit_price=_gross(li), external_item_id=str(li.get("id") or "")))
    bill_name = f"{o.get('billingAddressFirstName') or ''} {o.get('billingAddressLastName') or ''}".strip()
    channel = o.get("salesChannelName") or ""
    n = NOrder(external_id=str(o.get("externalSalesOrderNumber") or o.get("salesOrderNumber") or o["id"]),
               order_date=parse_dt(o["salesOrderDate"]) if o.get("salesOrderDate") else datetime.utcnow(),
               channel_status=f"JTL · {channel} · {STATUS_NAMES.get(status, status)}"[:50],
               total=float(o.get("totalGrossAmount") or 0), currency=o.get("currencyIso") or "EUR",
               buyer_name=bill_name or (o.get("billingAddressCompany") or ""),
               buyer_email=(o.get("billingAddressEmailAddress") or o.get("shipmentAddressEmailAddress") or "")[:200],
               cancelled=cancelled, shipped=not cancelled and status in SHIPPED,
               items=items, raw={"jtl_id": o.get("id"), "auftrag": o.get("salesOrderNumber"),
                                 "kanal": channel, "status": status,
                                 "rechnung": ", ".join(o.get("salesInvoiceNumbers") or [])
                                 if isinstance(o.get("salesInvoiceNumbers"), list) else (o.get("salesInvoiceNumbers") or "")})
    for k, v in _ship_addr(o).items():
        setattr(n, k, v)
    return n


class JtlConnector(Connector):
    channel = "jtl"
    title = "JTL-Wawi"
    fields = [("client_id", "Cloud: Client-ID (JTL-Partner-Portal)", "text"),
              ("client_secret", "Cloud: Client-Secret", "secret"),
              ("tenant_id", "Cloud: Tenant-ID der Wawi", "text"),
              ("url", "Lokal statt Cloud: Adresse des Wawi-API-Servers, z. B. http://1.2.3.4:5883/api/eazybusiness", "text"),
              ("api_key", "Lokal: API-Schlüssel (python -m app.cli jtl-anmelden)", "secret"),
              ("lager_id", "Lager-ID für den Bestandsabgleich (python -m app.cli jtl-lager)", "text"),
              ("firma_id", "Firmen-ID in der Wawi (nur bei mehreren Firmen)", "text"),
              ("ohne_kanaele", "Diese Verkaufskanäle NICHT über JTL holen, weil direkt angebunden (z. B. Amazon, eBay)", "text")]
    help = ("Holt die Aufträge aller Verkaufskanäle, die in JTL-Wawi hängen, und meldet auf Wunsch den Bestand "
            "an ein Wawi-Lager. Cloud: Wawi mit der JTL-Cloud verbinden und im JTL-Partner-Portal eine App mit "
            "Client-ID und Secret anlegen. Lokal: Adresse des API-Servers eintragen und "
            "<code>python -m app.cli jtl-anmelden</code> ausführen. Im Parallelbetrieb „Rechnungen erstellen“ "
            "ausschalten – JTL schreibt die Rechnungen. Siehe Anleitung.")

    def __init__(self, credentials: dict, client: httpx.Client | None = None):
        super().__init__(credentials)
        self.api = JtlApi(credentials, client)

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        skip = [x.strip().lower() for x in str(self.cred.get("ohne_kanaele") or "").split(",") if x.strip()]
        after = (since - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        found: dict[str, dict] = {}
        # neue Aufträge, dazu Aufträge mit neuem Versand- oder Stornodatum (Status-Änderung)
        for flt in ("salesOrderDateAfter", "lastShippingDateAfter", "cancelledDateAfter"):
            for o in self.api.pages("/v2/sales-orders", {flt: after}):
                found[str(o["id"])] = o
        out = []
        for oid, o in found.items():
            if any(s in (o.get("salesChannelName") or "").lower() for s in skip):
                continue  # kommt direkt über die eigene Anbindung – sonst doppelt
            lines = self.api.call("GET", f"/v2/sales-orders/{oid}/line-items") or []
            if isinstance(lines, dict):
                lines = lines.get("items") or []
            out.append(to_norder(o, lines))
        return out

    def push_stock(self, quantities: dict[str, int], listings: dict) -> dict[str, str | None]:
        """JTL kennt keine „Bestand setzen“-Buchung, nur Zu- und Abgänge. Wir buchen die Differenz
        zwischen dem Wawi-Bestand im Lager und der gewünschten Menge."""
        lager = str(self.cred.get("lager_id") or "").strip()
        if not lager:
            return {sku: "Keine Lager-ID eingetragen (python -m app.cli jtl-lager zeigt die Lager)" for sku in quantities}
        items = self.api.items_by_sku()
        res: dict[str, str | None] = {}
        for sku, qty in quantities.items():
            item = items.get(sku)
            if not item:
                res[sku] = "Artikel mit dieser SKU gibt es in der Wawi nicht"
                continue
            try:
                diff = round(max(0, int(qty)) - self.api.stock_total(item["id"], lager), 4)
                if diff:
                    self.api.call("POST", "/v2/stocks", json={
                        "warehouseId": lager, "itemId": item["id"], "quantity": diff,
                        "comment": "Bestandsabgleich Händler-ERP"})
                res[sku] = None
            except Exception as e:  # noqa: BLE001
                res[sku] = str(e)[:300]
        return res


# --- Einrichtung (Kommandozeile) ----------------------------------------------------------------

def register_onprem(url: str, log=print, wait_seconds: int = 600, client: httpx.Client | None = None) -> str:
    """App-Registrierung am lokalen Wawi-API-Server. Gibt den API-Schlüssel zurück (nur einmal sichtbar!)."""
    import secrets
    c = client or httpx.Client(base_url=url.rstrip("/"), timeout=60)
    challenge = secrets.token_hex(12)
    h = {"x-appid": APP_ID, "x-appversion": APP_VERSION, "api-version": API_VERSION,
         "x-challengecode": challenge, "Accept": "application/json"}
    body = {"AppId": APP_ID.split("/")[0], "DisplayName": "Händler-ERP", "Description":
            "Eigenes ERP: holt Aufträge, meldet Bestand", "Version": APP_VERSION, "ProviderName": "Händler-ERP",
            "ProviderWebsite": "https://github.com/michaschulze-arch/haendler-erp",
            "MandatoryApiScopes": ["all.read", "all.write"]}
    r = c.post("/authentication", json=body, headers=h)
    if r.status_code >= 400:
        raise RuntimeError(f"Registrierung abgelehnt (HTTP {r.status_code}): {r.text[:400]}")
    reg = r.json()
    reg_id = reg.get("RegistrationRequestId") or reg.get("registrationRequestId")
    log("Jetzt in JTL-Wawi: Admin → App-Registrierung → „Händler-ERP“ bestätigen. Ich warte …")
    until = time.time() + wait_seconds
    while time.time() < until:
        r = c.get(f"/authentication/{reg_id}", headers=h)
        if r.status_code < 400:
            j = r.json()
            token = j.get("Token") or j.get("token")
            key = (token.get("ApiKey") or token.get("apiKey")) if isinstance(token, dict) else token
            if key:
                return key
        time.sleep(5)
    raise RuntimeError("Keine Bestätigung in der Wawi innerhalb von 10 Minuten – bitte erneut starten.")


def import_products(api: JtlApi, s, company_id: int, take_stock: bool = False, warehouse_id: str = "",
                    log=print) -> dict:
    """Artikel aus der Wawi: fehlende anlegen, bei vorhandenen nur leere Felder (Name, EAN, Gewicht)
    ergänzen. Preise werden NICHT übernommen. Bestand nur mit take_stock (aus dem angegebenen Lager)."""
    from sqlalchemy import select

    from ..models import Product
    neu = ergaenzt = 0
    for i, it in enumerate(api.pages("/v2/items"), 1):
        sku = str(it.get("sKU") or "").strip()
        if not sku:
            continue
        name = (it.get("name") or "")[:500]
        row = s.scalar(select(Product).where(Product.company_id == company_id, Product.sku == sku))
        if not row:
            row = Product(company_id=company_id, sku=sku, name=name, stock=0)
            s.add(row)
            neu += 1
        else:
            ergaenzt += 1
        if not row.name and name:
            row.name = name
        gtin = str((it.get("identifiers") or {}).get("gtin") or "").strip()
        if not row.ean and gtin:
            row.ean = gtin[:20]
        w = (it.get("weights") or {}).get("shippingWeight") or (it.get("weights") or {}).get("itemWeigth")
        if not row.weight_g and w:
            row.weight_g = int(round(float(w) * 1000))  # JTL: Kilogramm
        if take_stock and warehouse_id:
            row.stock = max(int(api.stock_total(it["id"], warehouse_id)), 0)
        if i % 500 == 0:
            log(f"  {i} Artikel …")
            s.flush()
    s.commit()
    return {"neu": neu, "vorhanden": ergaenzt}
