"""Amazon Selling Partner API (SP-API), Region Europa.

Benötigt pro Verkäuferkonto: client_id, client_secret, refresh_token
(aus einer selbst registrierten "privaten" SP-API-App im Seller Central).
Name und Lieferadresse sind geschützte Daten: dafür wird ein
Restricted Data Token (RDT) geholt. Die App braucht dafür die Rolle
"Direkt-an-Verbraucher-Versand" (Direct-to-Consumer Shipping).
"""
import time
from datetime import datetime
from urllib.parse import quote

import httpx

from .base import Connector, NItem, NListing, NOrder, iso, parse_dt

TOKEN_URL = "https://api.amazon.com/auth/o2/token"
DEFAULT_ENDPOINT = "https://sellingpartnerapi-eu.amazon.com"
MARKETPLACE_DE = "A1PA6795UKMFR9"


IMAGE_SLOTS = ["main_product_image_locator"] + [f"other_product_image_locator_{i}" for i in range(1, 9)]


class AmazonConnector(Connector):
    channel = "amazon"
    title = "Amazon"
    content_fields = {"title", "bullets", "description", "keywords", "images"}
    image_alt = False   # Amazon kennt keine Bildbeschreibungen
    limits = {"title": 200, "bullet": 500, "bullets": 5, "description": 2000, "keywords": 250}
    fields = [("client_id", "LWA Client-ID (amzn1.application-oa2-client…)", "text"),
              ("client_secret", "LWA Client-Secret", "secret"),
              ("refresh_token", "Refresh-Token (Atzr|…)", "secret"),
              ("seller_id", "Händler-ID (Merchant Token)", "text"),
              ("orders_api", "Nur bei Problemen: „v0“ = alte Bestell-Schnittstelle (endet 27.03.2027)", "text")]
    help = ("Seller Central → Apps und Services → <b>Apps entwickeln</b> → Entwicklerprofil (private Entwicklung) → "
            "Rollen anfordern: Bestellungen, Direkt-an-Verbraucher-Versand, Produktauflistung, Steuerrechnungen → App anlegen → "
            "„LWA-Anmeldedaten anzeigen“ (Client-ID/Secret) → „Autorisieren“ (Refresh-Token). "
            "Händler-ID: Einstellungen → Kontoinformationen → Ihre Händler-Token.")

    def __init__(self, credentials):
        super().__init__(credentials)
        self.endpoint = credentials.get("endpoint", DEFAULT_ENDPOINT)
        self.marketplaces = credentials.get("marketplace_ids", [MARKETPLACE_DE])
        self.client = httpx.Client(timeout=60)

    def _access_token(self) -> str:
        r = self.client.post(TOKEN_URL, data={
            "grant_type": "refresh_token",
            "refresh_token": self.cred["refresh_token"],
            "client_id": self.cred["client_id"],
            "client_secret": self.cred["client_secret"],
        })
        r.raise_for_status()
        return r.json()["access_token"]

    def _rdt(self, access_token: str) -> str | None:
        """Token, mit dem getOrders auch Namen und Adressen liefert."""
        r = self.client.post(
            f"{self.endpoint}/tokens/2021-03-01/restrictedDataToken",
            headers={"x-amz-access-token": access_token},
            json={"restrictedResources": [{
                "method": "GET", "path": "/orders/v0/orders",
                "dataElements": ["buyerInfo", "shippingAddress"],
            }]},
        )
        if r.status_code != 200:
            return None  # App hat die Rolle nicht -> Abruf ohne Adressen
        return r.json()["restrictedDataToken"]

    def _get(self, path, token, params=None):
        for attempt in range(6):
            r = self.client.get(f"{self.endpoint}{path}", params=params,
                                headers={"x-amz-access-token": token})
            if r.status_code == 429:  # Anfragelimit: warten und erneut
                time.sleep(2 ** attempt * 2)
                continue
            r.raise_for_status()
            return r.json()["payload"]
        raise RuntimeError(f"Amazon Anfragelimit dauerhaft erreicht: {path}")

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        if str(self.cred.get("orders_api", "")).strip().lower() == "v0":
            return self._fetch_orders_v0(since)
        return self._fetch_orders_2026(since)

    def _search(self, token: str, params: dict) -> dict | None:
        """searchOrders. None = Zugriff auf Käuferdaten verweigert. Limit: nur wenige Aufrufe auf Vorrat,
        danach einer alle 3 Minuten – deshalb lange warten statt abbrechen."""
        for wait in (10, 30, 60, 180, 200, 0):
            r = self.client.get(f"{self.endpoint}/orders/2026-01-01/orders", params=params,
                                headers={"x-amz-access-token": token})
            if r.status_code == 429 and wait:
                time.sleep(wait)
                continue
            if r.status_code == 403 and "BUYER" in params["includedData"]:
                return None
            if r.status_code >= 300:
                raise RuntimeError(f"Amazon HTTP {r.status_code}: {r.text[:500]}")
            return r.json()
        raise RuntimeError("Amazon Anfragelimit dauerhaft erreicht")

    def _fetch_orders_2026(self, since: datetime) -> list[NOrder]:
        """Orders API 2026-01-01: Bestellungen mit Positionen und Anschrift in einem Abruf."""
        token = self._access_token()
        params = {"marketplaceIds": ",".join(self.marketplaces), "lastUpdatedAfter": iso(since),
                  "maxResultsPerPage": 100, "includedData": "BUYER,RECIPIENT,PROCEEDS,FULFILLMENT"}
        result = []
        while True:
            data = self._search(token, params)
            if data is None:  # App ohne Rolle für Käuferdaten: ohne Anschrift weiter
                params["includedData"] = "PROCEEDS,FULFILLMENT"
                continue
            result += [n for n in map(self._order_2026, data.get("orders") or []) if n]
            nxt = (data.get("pagination") or {}).get("nextToken")
            if not nxt:
                return result
            params["paginationToken"] = nxt

    def _order_2026(self, o: dict) -> NOrder | None:
        ff = o.get("fulfillment") or {}
        status = ff.get("fulfillmentStatus", "")
        if status in ("PENDING", "PENDING_AVAILABILITY"):
            return None  # noch nicht bezahlt bzw. Vorbestellung

        def money(m) -> float:
            return float((m or {}).get("amount") or 0)

        items = []
        for it in o.get("orderItems") or []:
            product, qty = it.get("product") or {}, int(it.get("quantityOrdered") or 0)
            unit = money((product.get("price") or {}).get("unitPrice"))
            if not unit and qty:
                parts = (it.get("proceeds") or {}).get("breakdowns") or []
                unit = round(sum(money(b.get("subtotal")) for b in parts if b.get("type") == "ITEM") / qty, 2)
            items.append(NItem(sku=product.get("sellerSku", ""), title=product.get("title", ""),
                               external_item_id=it.get("orderItemId", ""), quantity=qty, unit_price=unit))
        addr = (o.get("recipient") or {}).get("deliveryAddress") or {}
        buyer = o.get("buyer") or {}
        total = (o.get("proceeds") or {}).get("grandTotal") or {}
        return NOrder(
            external_id=o["orderId"], order_date=parse_dt(o["createdTime"]), channel_status=status.title(),
            total=money(total), currency=total.get("currencyCode") or "EUR",
            buyer_name=buyer.get("buyerName") or addr.get("name", ""), buyer_email=buyer.get("buyerEmail", ""),
            ship_name=addr.get("name", ""), ship_company=addr.get("companyName", "") or "",
            ship_street=addr.get("addressLine1", "") or "",
            ship_street2=" ".join(filter(None, [addr.get("addressLine2"), addr.get("addressLine3")])),
            ship_zip=addr.get("postalCode", ""), ship_city=addr.get("city", ""),
            ship_country=addr.get("countryCode") or "DE", ship_phone=addr.get("phone", "") or "",
            is_prime="PRIME" in (o.get("programs") or []), fulfilled_by_channel=ff.get("fulfilledBy") == "AMAZON",
            cancelled=status == "CANCELLED", shipped=status == "SHIPPED", items=items,
            raw={**o, "MarketplaceId": (o.get("salesChannel") or {}).get("marketplaceId")})

    def _fetch_orders_v0(self, since: datetime) -> list[NOrder]:
        """Alte Orders API v0 – wird am 27.03.2027 abgeschaltet."""
        token = self._access_token()
        rdt = self._rdt(token) or token
        params = {
            "MarketplaceIds": ",".join(self.marketplaces),
            "LastUpdatedAfter": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "MaxResultsPerPage": 100,
        }
        raw_orders = []
        while True:
            payload = self._get("/orders/v0/orders", rdt, params)
            raw_orders += payload.get("Orders", [])
            nxt = payload.get("NextToken")
            if not nxt:
                break
            params = {"MarketplaceIds": params["MarketplaceIds"], "NextToken": nxt}
            time.sleep(1)

        result = []
        for o in raw_orders:
            if o.get("OrderStatus") == "Pending":
                continue  # noch nicht bezahlt, Adresse fehlt; kommt beim nächsten Abruf
            items = []
            next_token = None
            while True:
                p = {"NextToken": next_token} if next_token else None
                payload = self._get(f"/orders/v0/orders/{o['AmazonOrderId']}/orderItems",
                                    token, p)
                for it in payload.get("OrderItems", []):
                    qty = int(it.get("QuantityOrdered", 0))
                    total = float((it.get("ItemPrice") or {}).get("Amount", 0))
                    items.append(NItem(sku=it.get("SellerSKU", ""), title=it.get("Title", ""),
                                       external_item_id=it.get("OrderItemId", ""),
                                       quantity=qty, unit_price=round(total / qty, 2) if qty else 0))
                next_token = payload.get("NextToken")
                if not next_token:
                    break
            time.sleep(0.5)

            addr = o.get("ShippingAddress") or {}
            buyer = o.get("BuyerInfo") or {}
            total = o.get("OrderTotal") or {}
            result.append(NOrder(
                external_id=o["AmazonOrderId"],
                order_date=parse_dt(o["PurchaseDate"]),
                channel_status=o.get("OrderStatus", ""),
                total=float(total.get("Amount", 0)),
                currency=total.get("CurrencyCode", "EUR"),
                buyer_name=buyer.get("BuyerName", "") or addr.get("Name", ""),
                buyer_email=buyer.get("BuyerEmail", ""),
                ship_name=addr.get("Name", ""),
                ship_company=addr.get("CompanyName", "") or "",
                ship_street=addr.get("AddressLine1", "") or "",
                ship_street2=" ".join(filter(None, [addr.get("AddressLine2"), addr.get("AddressLine3")])),
                ship_zip=addr.get("PostalCode", ""),
                ship_city=addr.get("City", ""),
                ship_country=addr.get("CountryCode", "DE"),
                ship_phone=addr.get("Phone", "") or "",
                is_prime=bool(o.get("IsPrime")),
                fulfilled_by_channel=o.get("FulfillmentChannel") == "AFN",  # FBA
                cancelled=o.get("OrderStatus") == "Canceled",
                shipped=o.get("OrderStatus") == "Shipped",
                items=items, raw=o,
            ))
        return result

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        token = self._access_token()
        body = {
            "marketplaceId": order.raw.get("MarketplaceId") or self.marketplaces[0],
            "packageDetail": {
                "packageReferenceId": "1",
                "carrierCode": carrier,
                "shippingMethod": "Paket",
                "trackingNumber": tracking_number,
                "shipDate": iso(ship_date),
                "orderItems": [{"orderItemId": i.external_item_id, "quantity": i.quantity}
                               for i in order.items if i.external_item_id],
            },
        }
        for attempt in range(5):
            r = self.client.post(
                f"{self.endpoint}/orders/v0/orders/{order.external_id}/shipmentConfirmation",
                headers={"x-amz-access-token": token}, json=body)
            if r.status_code == 429:
                time.sleep(2 ** attempt * 2)
                continue
            if r.status_code >= 300:
                raise RuntimeError(f"Amazon HTTP {r.status_code}: {r.text[:500]}")
            return
        raise RuntimeError("Amazon Anfragelimit erreicht")

    # ---------------- Versand über Amazon kaufen (Merchant Fulfillment API v0)
    def _mfn(self, method: str, path: str, body: dict | None = None) -> dict:
        r = self.client.request(method, f"{self.endpoint}/mfn/v0{path}", json=body,
                                headers={"x-amz-access-token": self._access_token()})
        if r.status_code >= 300:
            raise RuntimeError(f"Amazon HTTP {r.status_code}: {r.text[:500]}")
        return r.json().get("payload") or {}

    def shipping_services(self, details: dict) -> list[dict]:
        res = self._mfn("POST", "/eligibleShippingServices", {"ShipmentRequestDetails": details})
        out = [{"id": x["ShippingServiceId"], "offer": x.get("ShippingServiceOfferId", ""),
                "name": x.get("ShippingServiceName", ""), "carrier": x.get("CarrierName", ""),
                "price": float(x["Rate"]["Amount"]), "currency": x["Rate"]["CurrencyCode"],
                "delivery": (x.get("LatestEstimatedDeliveryDate") or "")[:10]}
               for x in res.get("ShippingServiceList") or []
               if not x.get("RequiresAdditionalSellerInputs")]
        return sorted(out, key=lambda x: x["price"])

    def buy_label(self, details: dict, service_id: str, offer_id: str) -> dict:
        # kein automatischer zweiter Versuch: jeder Aufruf kostet Porto
        body = {"ShipmentRequestDetails": details, "ShippingServiceId": service_id}
        if offer_id:
            body["ShippingServiceOfferId"] = offer_id
        return self._mfn("POST", "/shipments", body)

    def cancel_shipment(self, shipment_id: str):
        self._mfn("DELETE", f"/shipments/{quote(shipment_id, safe='')}")

    def upload_invoice(self, order, invoice_number, pdf: bytes, is_correction: bool,
                       total: str, vat: str):
        """Rechnung zur Bestellung bei Amazon hochladen (Feed UPLOAD_VAT_INVOICE).
        Die SP-API-App braucht dafür die Rolle "Steuerrechnungen" (Tax Invoicing)."""
        token = self._access_token()
        h = {"x-amz-access-token": token}
        r = self.client.post(f"{self.endpoint}/feeds/2021-06-30/documents", headers=h,
                             json={"contentType": "application/pdf"})
        if r.status_code >= 300:
            raise RuntimeError(f"Amazon Feed-Dokument: HTTP {r.status_code} {r.text[:300]}")
        doc = r.json()
        up = httpx.put(doc["url"], content=pdf, headers={"Content-Type": "application/pdf"}, timeout=60)
        if up.status_code >= 300:
            raise RuntimeError(f"Amazon Upload: HTTP {up.status_code}")
        options = {"metadata:orderid": order.external_id,
                   "metadata:invoicenumber": invoice_number,
                   "metadata:documenttype": "CreditNote" if is_correction else "Invoice",
                   "metadata:totalamount": total, "metadata:totalvatamount": vat}
        if is_correction:
            options["metadata:transactionid"] = invoice_number
        r = self.client.post(f"{self.endpoint}/feeds/2021-06-30/feeds", headers=h, json={
            "feedType": "UPLOAD_VAT_INVOICE",
            "marketplaceIds": [order.raw.get("MarketplaceId") or self.marketplaces[0]],
            "inputFeedDocumentId": doc["feedDocumentId"], "feedOptions": options})
        if r.status_code >= 300:
            raise RuntimeError(f"Amazon Feed: HTTP {r.status_code} {r.text[:300]}")

    # ---------------- Angebote / Inhalte (Listings Items API 2021-08-01)
    # Benötigt zusätzlich: seller_id (Händler-ID aus Seller Central > Einstellungen > Kontoinfo)
    # und die Rolle "Produktauflistung" (Product Listing) für die App.

    @property
    def _lang(self):
        return self.cred.get("language_tag", "de_DE")

    def _parse_listing(self, item: dict) -> NListing:
        mp = self.marketplaces[0]
        attrs = item.get("attributes") or {}

        def vals(name):
            return [a.get("value") for a in attrs.get(name, [])
                    if a.get("marketplace_id") in (None, mp) and a.get("value") is not None]

        images = []
        for slot in IMAGE_SLOTS:
            for a in attrs.get(slot, []):
                if a.get("marketplace_id") in (None, mp) and a.get("media_location"):
                    images.append({"url": a["media_location"], "alt": "", "id": slot})
        summ = next((x for x in item.get("summaries", []) if x.get("marketplaceId") == mp),
                    (item.get("summaries") or [{}])[0])
        if not images and (summ.get("mainImage") or {}).get("link"):
            images.append({"url": summ["mainImage"]["link"], "alt": "", "id": "main_product_image_locator"})
        price = None
        try:
            price = float(attrs["purchasable_offer"][0]["our_price"][0]["schedule"][0]["value_with_tax"])
        except (KeyError, IndexError, TypeError, ValueError):
            pass
        return NListing(
            external_id=item["sku"], sku=item["sku"], skus=[item["sku"]],
            product_type=summ.get("productType", ""), asin=summ.get("asin", ""),
            status=",".join(summ.get("status", [])), price=price, raw=item,
            content={"title": (vals("item_name") or [summ.get("itemName", "")])[0],
                     "bullets": vals("bullet_point"),
                     "description": (vals("product_description") or [""])[0],
                     "keywords": (vals("generic_keyword") or [""])[0],
                     "images": images})

    def fetch_listings(self, known_skus):
        token = self._access_token()
        seller = self.cred["seller_id"]
        base = f"{self.endpoint}/listings/2021-08-01/items/{seller}"
        params = {"marketplaceIds": self.marketplaces[0], "includedData": "summaries,attributes",
                  "issueLocale": self._lang, "pageSize": 20}
        out, seen = [], set()
        while True:  # alle Angebote seitenweise (searchListingsItems)
            r = self.client.get(base, params=params, headers={"x-amz-access-token": token})
            if r.status_code == 429:
                time.sleep(3)
                continue
            if r.status_code >= 300:
                break  # Suche nicht verfügbar -> unten einzeln über bekannte SKUs
            data = r.json()
            for item in data.get("items", []):
                out.append(self._parse_listing(item))
                seen.add(item["sku"])
            nxt = (data.get("pagination") or {}).get("nextToken")
            if not nxt:
                break
            params["pageToken"] = nxt
            time.sleep(0.25)
        single = {k: v for k, v in params.items() if k not in ("pageSize", "pageToken")}
        for sku in known_skus:
            if sku in seen:
                continue
            for _ in range(5):
                r = self.client.get(f"{base}/{quote(sku, safe='')}", params=single,
                                    headers={"x-amz-access-token": token})
                if r.status_code != 429:
                    break
                time.sleep(3)
            if r.status_code == 200:
                out.append(self._parse_listing(r.json()))
            time.sleep(0.25)
        return out

    def push_listing(self, listing, new, validate_only=False):
        mp, lang = self.marketplaces[0], self._lang
        old = listing.live or {}
        patches = []

        def text(v):
            return [{"value": v, "language_tag": lang, "marketplace_id": mp}]

        if new.get("title") != old.get("title"):
            patches.append({"op": "replace", "path": "/attributes/item_name", "value": text(new["title"])})
        if new.get("bullets") != old.get("bullets"):
            patches.append({"op": "replace", "path": "/attributes/bullet_point",
                            "value": [{"value": b, "language_tag": lang, "marketplace_id": mp}
                                      for b in new.get("bullets", []) if b]})
        if new.get("description") != old.get("description"):
            patches.append({"op": "replace", "path": "/attributes/product_description",
                            "value": text(new["description"])})
        if new.get("keywords") != old.get("keywords"):
            patches.append({"op": "replace", "path": "/attributes/generic_keyword",
                            "value": text(new["keywords"])})
        new_imgs = [i["url"] for i in new.get("images", []) if i.get("url")]
        old_imgs = [i["url"] for i in old.get("images", []) if i.get("url")]
        if new_imgs != old_imgs:
            for slot, url in zip(IMAGE_SLOTS, new_imgs):
                patches.append({"op": "replace", "path": f"/attributes/{slot}",
                                "value": [{"media_location": url, "marketplace_id": mp}]})
            for slot in IMAGE_SLOTS[len(new_imgs):len(old_imgs)]:
                patches.append({"op": "delete", "path": f"/attributes/{slot}",
                                "value": [{"marketplace_id": mp}]})
        if not patches:
            return ["Keine Änderungen"]
        params = {"marketplaceIds": mp, "issueLocale": lang}
        if validate_only:
            params["mode"] = "VALIDATION_PREVIEW"
        r = self.client.patch(
            f"{self.endpoint}/listings/2021-08-01/items/{self.cred['seller_id']}/{quote(listing.sku, safe='')}",
            params=params, headers={"x-amz-access-token": self._access_token()},
            json={"productType": listing.product_type or "PRODUCT", "patches": patches})
        if r.status_code >= 300 and r.status_code != 400:
            raise RuntimeError(f"Amazon HTTP {r.status_code}: {r.text[:500]}")
        body = r.json()
        issues = [f"{i.get('severity', '')}: {i.get('message', '')}"
                  + (f" ({', '.join(i.get('attributeNames', []))})" if i.get("attributeNames") else "")
                  for i in body.get("issues", [])]
        if body.get("status") == "INVALID" or r.status_code == 400:
            raise RuntimeError("Amazon lehnt ab: " + " | ".join(issues or [r.text[:300]]))
        return issues or [("Amazon-Prüfung ohne Beanstandung" if validate_only
                           else "Von Amazon angenommen (Übernahme kann einige Minuten dauern)")]

    def push_stock(self, quantities, listings):
        """Bestand je SKU über die Listings Items API (fulfillment_availability, Händlerversand)."""
        token, res = self._access_token(), {}
        mp = self.marketplaces[0]
        for sku, qty in quantities.items():
            lst = listings.get(sku)
            body = {"productType": (lst.product_type if lst and lst.product_type else "PRODUCT"),
                    "patches": [{"op": "replace", "path": "/attributes/fulfillment_availability",
                                 "value": [{"fulfillment_channel_code": "DEFAULT", "quantity": int(qty)}]}]}
            for _ in range(5):
                r = self.client.patch(
                    f"{self.endpoint}/listings/2021-08-01/items/{self.cred['seller_id']}/{quote(sku, safe='')}",
                    params={"marketplaceIds": mp, "issueLocale": self._lang},
                    headers={"x-amz-access-token": token}, json=body)
                if r.status_code != 429:
                    break
                time.sleep(2)
            try:
                b = r.json()
            except ValueError:
                b = {}
            if r.status_code >= 300 or b.get("status") == "INVALID":
                msgs = [i.get("message", "") for i in b.get("issues", [])] or [r.text[:200]]
                res[sku] = f"Amazon: {' | '.join(msgs)}"
            else:
                res[sku] = None
            time.sleep(0.25)
        return res
