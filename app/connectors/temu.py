"""Temu (Local Seller, EU) über die Temu Open API / Partner Platform.

ACHTUNG: Nach der öffentlichen Doku gebaut, noch nicht mit echtem Zugang getestet.
Beim ersten Abruf bitte das Abruf-Protokoll prüfen und Fehlermeldungen schicken.

Zugang (einmalig, Temu muss die App freigeben):
1. https://partner-eu.temu.com → Konto anlegen → Partnertyp „Self-developed applications seller“.
2. Mit dem Haupt-Konto des Seller Centers verknüpfen („You are a local seller“).
3. App anlegen, Rechte für Bestellungen, Versand und Artikel/Bestand wählen, Fragebogen ausfüllen.
   Dort die IP-Adresse des Servers eintragen (nur von dort sind Abrufe erlaubt).
4. Nach der Freigabe: App Key + App Secret aus der Partner Platform, Access Token aus dem
   Seller Center → Systemverwaltung → Autorisierung (seller-eu.temu.com/open-platform/client-manage).

Benötigt: app_key, app_secret, access_token. Optional: region (eu|us|global), carrier_id.
"""
import hashlib
import json
import time
from datetime import datetime, timedelta, timezone

import httpx

from .base import Connector, NItem, NOrder

HOSTS = {"eu": "https://openapi-b-eu.temu.com/openapi/router",
         "us": "https://openapi-b-us.temu.com/openapi/router",
         "global": "https://openapi-b-global.temu.com/openapi/router"}
STATUS = {1: "Ausstehend", 2: "Nicht versendet", 3: "Storniert", 4: "Versendet", 5: "Zugestellt",
          41: "Teilweise versendet", 51: "Teilweise zugestellt"}
REGION_DE = 76
COUNTRY_BY_REGION = {76: "DE", 13: "AT", 20: "BE", 141: "NL", 69: "FR", 98: "IT", 186: "ES", 162: "PL", 114: "LU",
                     192: "CH", 54: "DK", 53: "CZ"}


def sign(secret: str, params: dict) -> str:
    """Temu-Signatur: Parameter nach Namen sortieren, name+wert aneinanderhängen (Objekte als kompaktes JSON),
    vorne und hinten das App-Secret, MD5, Großbuchstaben."""
    parts = []
    for k, v in sorted(params.items()):
        if v is None:
            continue
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        parts.append(f"{k}{s}")
    return hashlib.md5(f"{secret}{''.join(parts)}{secret}".encode("utf-8")).hexdigest().upper()


class TemuError(RuntimeError):
    pass


class TemuConnector(Connector):
    channel = "temu"
    title = "Temu"
    fields = [("app_key", "App Key", "text"), ("app_secret", "App Secret", "secret"),
              ("access_token", "Access Token", "secret"), ("region", "Region (eu, us oder global)", "text"),
              ("carrier_id", "Temu-ID des Versanddienstleisters DHL (leer = automatisch)", "text")]
    help = ("Temu Partner Platform (partner-eu.temu.com) → „Self-developed applications seller“ → App anlegen und "
            "freigeben lassen, dabei die IP des Servers eintragen. App Key/Secret stehen in der Partner Platform, den "
            "Access Token zeigt das Seller Center unter Systemverwaltung → Autorisierung. (Noch nicht mit echtem "
            "Zugang getestet – Fehlermeldung bitte schicken.)")

    def __init__(self, credentials: dict, client: httpx.Client | None = None):
        super().__init__(credentials)
        self._client = client

    # ---------- Grundaufruf ----------
    def call(self, api_type: str, **params) -> dict | list:
        body = {"type": api_type, "app_key": self.cred["app_key"], "access_token": self.cred["access_token"],
                "data_type": "JSON", "timestamp": int(time.time()), **params}
        body["sign"] = sign(self.cred["app_secret"], body)
        url = HOSTS.get((self.cred.get("region") or "eu").strip().lower(), HOSTS["eu"])
        client = self._client or httpx.Client(timeout=60)
        try:
            for attempt in range(4):
                r = client.post(url, json=body)
                if r.status_code == 429 and attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                break
        finally:
            if not self._client:
                client.close()
        if r.status_code >= 300:
            raise TemuError(f"Temu HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        if not data.get("success"):
            raise TemuError(f"Temu {api_type}: {data.get('errorCode')} {data.get('errorMsg')}")
        return data.get("result") or {}

    # ---------- Bestellungen ----------
    def fetch_orders(self, since: datetime) -> list[NOrder]:
        start = int((since - timedelta(minutes=5)).timestamp())
        end = int(time.time())
        result, page = [], 1
        while True:
            res = self.call("bg.order.list.v2.get", pageNumber=page, pageSize=100,
                            updateAtStart=start, updateAtEnd=end)
            items = res.get("pageItems") or []
            for po in items:
                n = self._to_order(po)
                if n:
                    result.append(n)
            if len(items) < 100 or page * 100 >= int(res.get("totalItemNum") or 0):
                break
            page += 1
        return result

    def _to_order(self, po: dict) -> NOrder | None:
        head = po.get("parentOrderMap") or {}
        lines = po.get("orderList") or []
        sn = head.get("parentOrderSn")
        if not sn:
            return None
        status = int(head.get("parentOrderStatus") or 0)
        # Preise und Adresse kommen bei Temu aus eigenen Abfragen
        amounts = {}
        try:
            amounts = self.call("bg.order.amount.query", parentOrderSn=sn)
        except TemuError:
            pass
        unit_by_sn = {}
        for a in (amounts.get("orderList") or []):
            price = (a.get("unitRetailPriceVatIncl") or a.get("unitRetailPrice") or {}).get("amount")
            if a.get("orderSn") and price is not None:
                unit_by_sn[a["orderSn"]] = float(price)
        head_amt = amounts.get("parentOrderMap") or {}
        addr = {}
        if status == 2:  # Adresse erst, wenn die Bestellung versandbereit ist (vorher kann der Kunde sie noch ändern)
            try:
                addr = self.call("bg.order.decryptshippinginfo.get", parentOrderSn=sn)
            except TemuError:
                try:
                    addr = self.call("bg.order.shippinginfo.v2.get", parentOrderSn=sn)
                except TemuError:
                    addr = {}
        items = []
        for o in lines:
            qty = int(o.get("quantity") or 0) - int(o.get("canceledQuantityBeforeShipment") or 0)
            if qty <= 0:
                continue
            prod = (o.get("productList") or [{}])[0]
            sku = prod.get("extCode") or str(o.get("skuId") or "")
            items.append(NItem(sku=sku, title=(o.get("originalGoodsName") or o.get("goodsName") or "")
                               + (f" – {o.get('originalSpecName') or o.get('spec')}" if (o.get("originalSpecName") or o.get("spec")) else ""),
                               quantity=qty, unit_price=unit_by_sn.get(o.get("orderSn"), 0.0),
                               external_item_id=f"{o.get('orderSn')}|{o.get('goodsId')}|{o.get('skuId')}|{qty}"))
        total = (head_amt.get("customerPaid") or head_amt.get("retailPriceTotalTaxIncl") or {}).get("amount")
        if total is None:
            total = sum(i.unit_price * i.quantity for i in items)
        extra = addr.get("addressExtra") or {}
        name = addr.get("receiptName") or f"{extra.get('firstName', '')} {extra.get('lastName', '')}".strip()
        created = head.get("parentOrderTime") or (lines[0].get("orderCreateTime") if lines else None) or time.time()
        return NOrder(
            external_id=sn, order_date=datetime.fromtimestamp(int(created), timezone.utc).replace(tzinfo=None),
            channel_status=STATUS.get(status, str(status)), total=round(float(total), 2),
            currency=(head_amt.get("customerPaid") or {}).get("currency") or "EUR",
            buyer_name=name, buyer_email=addr.get("mail") or "", ship_name=name,
            ship_street=addr.get("addressLine1") or "", ship_street2=addr.get("addressLine2") or "",
            ship_zip=addr.get("postCode") or "", ship_city=addr.get("regionName3") or addr.get("regionName2") or "",
            ship_country=COUNTRY_BY_REGION.get(int(head.get("regionId") or REGION_DE), "DE"),
            ship_phone=addr.get("mobile") or "",
            cancelled=status == 3 or not items, shipped=status in (4, 5, 51),
            items=items, raw=po)

    # ---------- Versand melden ----------
    def _carrier_id(self, order) -> int:
        if self.cred.get("carrier_id"):
            return int(self.cred["carrier_id"])
        region = int((order.raw.get("parentOrderMap") or {}).get("regionId") or REGION_DE)
        for c in self.call("bg.logistics.companies.get", regionId=region) or []:
            name = f"{c.get('logisticsServiceProviderName', '')} {c.get('logisticsBrandName', '')}".upper()
            if "DHL" in name and "EXPRESS" not in name:
                return int(c["logisticsServiceProviderId"])
        raise TemuError("DHL nicht in der Temu-Versanddienstleisterliste gefunden – bitte Temu-ID von DHL in den Einstellungen eintragen")

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        sn = order.external_id
        infos = []
        for i in order.items:
            for part in i.external_item_id.split(","):
                f = part.split("|")
                if len(f) == 4 and f[0]:
                    infos.append({"parentOrderSn": sn, "orderSn": f[0], "goodsId": int(f[1]),
                                  "skuId": int(f[2]), "quantity": int(f[3])})
        if not infos:
            raise TemuError("Keine Temu-Positionen zur Bestellung gespeichert")
        self.call("bg.logistics.shipment.v2.confirm", sendType=0,
                  sendRequestList=[{"carrierId": self._carrier_id(order), "trackingNumber": tracking_number,
                                    "orderSendInfoList": infos}])

    # ---------- Bestand ----------
    def _sku_map(self, skus: list[str]) -> dict[str, tuple[int, int]]:
        """Eigene SKU (bei Temu: outSkuSn / Artikelnummer) -> (goodsId, skuId)."""
        found = {}
        for i in range(0, len(skus), 50):
            token = None
            while True:
                params = {"outSkuSnList": skus[i:i + 50], "pageSize": 100}
                if token:
                    params["pageToken"] = token
                res = self.call("temu.local.sku.list.retrieve", **params)
                for s in res.get("skuList") or []:
                    if s.get("outSkuSn"):
                        found[s["outSkuSn"]] = (int(s["goodsId"]), int(s["skuId"]))
                token = (res.get("pagination") or {}).get("nextToken")
                if not token:
                    break
        return found

    def push_stock(self, quantities, listings):
        res = {}
        ids = self._sku_map(list(quantities))
        by_goods: dict[int, list] = {}
        for sku, qty in quantities.items():
            if sku not in ids:
                res[sku] = "Artikelnummer bei Temu nicht gefunden (Feld „Artikelnummer/SKU“ im Temu-Angebot prüfen)"
                continue
            g, k = ids[sku]
            by_goods.setdefault(g, []).append((sku, k, max(0, int(qty))))
        for goods_id, rows in by_goods.items():
            try:
                out = self.call("bg.local.goods.stock.edit", goodsId=goods_id,
                                skuStockTargetList=[{"skuId": k, "stockTarget": q} for _, k, q in rows])
                errs = {int(x.get("skuId") or 0): x.get("errorMsg") or str(x.get("errorCode"))
                        for x in (out.get("skuStockEditStatusInfoList") or []) if x.get("stockEditStatus") is False}
                for sku, k, _ in rows:
                    res[sku] = errs.get(k)
            except Exception as e:  # noqa: BLE001
                for sku, _, _ in rows:
                    res[sku] = str(e)[:300]
        return res
