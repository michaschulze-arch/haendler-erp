"""Shopify Admin GraphQL API.

Benötigt: shop (z. B. "mein-shop" für mein-shop.myshopify.com) und
access_token einer eigenen App (Einstellungen > Apps > Apps entwickeln)
mit den Rechten read_orders (Stufe 1) sowie write_orders und
write_merchant_managed_fulfillment_orders (für Tracking, Stufe 2).
"""
from datetime import datetime

import httpx

from .base import Connector, NItem, NListing, NOrder, parse_dt

QUERY = """
query($cursor: String, $q: String) {
  orders(first: 50, after: $cursor, query: $q, sortKey: UPDATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id name createdAt cancelledAt email sourceName
      displayFinancialStatus displayFulfillmentStatus
      totalPriceSet { shopMoney { amount currencyCode } }
      customer { displayName }
      shippingAddress { name company address1 address2 zip city countryCodeV2 phone }
      lineItems(first: 100) {
        nodes { id sku title quantity originalUnitPriceSet { shopMoney { amount } } }
      }
    }
  }
}
"""


FO_QUERY = """
query($id: ID!) { order(id: $id) { fulfillmentOrders(first: 20) { nodes { id status } } } }
"""
FULFILL = """
mutation($f: FulfillmentInput!) {
  fulfillmentCreate(fulfillment: $f) { fulfillment { id } userErrors { field message } }
}
"""


PRODUCTS_QUERY = """
query($cursor: String) {
  products(first: 50, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id title handle descriptionHtml status productType tags
      seo { title description }
      media(first: 30) { nodes { ... on MediaImage { id alt image { url } } } }
      variants(first: 100) { nodes { sku price title } }
    }
  }
}
"""
PRODUCT_UPDATE = """
mutation($p: ProductUpdateInput!, $m: [CreateMediaInput!]) {
  productUpdate(product: $p, media: $m) { product { id } userErrors { field message } }
}
"""
FILE_UPDATE = """
mutation($f: [FileUpdateInput!]!) { fileUpdate(files: $f) { userErrors { field message } } }
"""


class ShopifyConnector(Connector):
    channel = "shopify"
    title = "Shopify"
    content_fields = {"title", "description", "seo_title", "seo_description", "images"}
    image_alt = True
    limits = {"title": 255, "seo_title": 70, "seo_description": 320}
    fields = [("shop", "Shop-Name (aus mein-shop.myshopify.com nur „mein-shop“)", "text"),
              ("access_token", "Admin-API-Zugriffstoken (shpat_…)", "secret")]
    help = ("Shopify-Admin → Einstellungen → Apps → <b>Apps entwickeln</b> → App erstellen → Admin-API-Rechte: read_orders, write_orders, "
            "read_products, write_products, read_inventory, write_inventory, read_merchant_managed_fulfillment_orders, "
            "write_merchant_managed_fulfillment_orders, read_locations → installieren → Token kopieren (wird nur einmal angezeigt).")

    def fetch_listings(self, known_skus):
        out, cursor = [], None
        with httpx.Client(timeout=60) as client:
            while True:
                data = self._gql(client, PRODUCTS_QUERY, {"cursor": cursor})["products"]
                for p in data["nodes"]:
                    skus = [v["sku"] for v in p["variants"]["nodes"] if v.get("sku")]
                    prices = [float(v["price"]) for v in p["variants"]["nodes"] if v.get("price")]
                    out.append(NListing(
                        external_id=p["id"], sku=skus[0] if skus else "", skus=skus,
                        product_type=p.get("productType") or "", status=p.get("status", ""),
                        price=min(prices) if prices else None, raw=p,
                        content={"title": p["title"], "bullets": [], "description": p.get("descriptionHtml") or "",
                                 "keywords": ", ".join(p.get("tags") or []),
                                 "seo_title": (p.get("seo") or {}).get("title") or "",
                                 "seo_description": (p.get("seo") or {}).get("description") or "",
                                 "images": [{"url": m["image"]["url"], "alt": m.get("alt") or "", "id": m["id"]}
                                            for m in p["media"]["nodes"] if m and m.get("image")]}))
                if not data["pageInfo"]["hasNextPage"]:
                    break
                cursor = data["pageInfo"]["endCursor"]
        return out

    def push_listing(self, listing, new, validate_only=False):
        if validate_only:
            return ["Shopify bietet keine Vorabprüfung – Zeichengrenzen wurden lokal geprüft"]
        old = listing.live or {}
        p = {"id": listing.external_id}
        for f, key in [("title", "title"), ("description", "descriptionHtml")]:
            if new.get(f) != old.get(f):
                p[key] = new.get(f, "")
        if new.get("seo_title") != old.get("seo_title") or new.get("seo_description") != old.get("seo_description"):
            p["seo"] = {"title": new.get("seo_title", ""), "description": new.get("seo_description", "")}
        old_ids = {i["id"] for i in old.get("images", []) if i.get("id")}
        add = [{"originalSource": i["url"], "alt": i.get("alt", ""), "mediaContentType": "IMAGE"}
               for i in new.get("images", []) if i.get("url") and not i.get("id")]
        alt_changes = [{"id": i["id"], "alt": i.get("alt", "")} for i in new.get("images", [])
                       if i.get("id") in old_ids and i.get("alt", "") !=
                       next((o.get("alt", "") for o in old["images"] if o.get("id") == i["id"]), "")]
        msgs = []
        with httpx.Client(timeout=60) as client:
            if len(p) > 1 or add:
                res = self._gql(client, PRODUCT_UPDATE, {"p": p, "m": add or None})["productUpdate"]
                if res["userErrors"]:
                    raise RuntimeError(f"Shopify: {res['userErrors']}")
                msgs.append("Produkt aktualisiert" + (f", {len(add)} Bild(er) hinzugefügt" if add else ""))
            if alt_changes:
                res = self._gql(client, FILE_UPDATE, {"f": alt_changes})["fileUpdate"]
                if res["userErrors"]:
                    raise RuntimeError(f"Shopify Bildbeschreibungen: {res['userErrors']}")
                msgs.append(f"{len(alt_changes)} Bildbeschreibung(en) geändert")
        removed = old_ids - {i.get("id") for i in new.get("images", [])}
        if removed:
            msgs.append(f"Hinweis: {len(removed)} entfernte(s) Bild(er) bitte im Shopify-Admin löschen")
        return msgs or ["Keine Änderungen"]

    def _gql(self, client, query, variables):
        version = self.cred.get("api_version", "2025-10")
        url = f"https://{self.cred['shop']}.myshopify.com/admin/api/{version}/graphql.json"
        r = client.post(url, headers={"X-Shopify-Access-Token": self.cred["access_token"]},
                        json={"query": query, "variables": variables})
        r.raise_for_status()
        body = r.json()
        if body.get("errors"):
            raise RuntimeError(f"Shopify: {body['errors']}")
        return body["data"]

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        with httpx.Client(timeout=60) as client:
            data = self._gql(client, FO_QUERY, {"id": order.raw["id"]})
            fos = [n["id"] for n in data["order"]["fulfillmentOrders"]["nodes"]
                   if n["status"] in ("OPEN", "IN_PROGRESS")]
            if not fos:
                return  # bereits im Shop als versendet markiert
            res = self._gql(client, FULFILL, {"f": {
                "lineItemsByFulfillmentOrder": [{"fulfillmentOrderId": f} for f in fos],
                "trackingInfo": {"company": carrier, "number": tracking_number, "url": tracking_url},
                "notifyCustomer": bool(self.cred.get("notify_customer", True)),
            }})["fulfillmentCreate"]
            if res["userErrors"]:
                raise RuntimeError(f"Shopify: {res['userErrors']}")

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        version = self.cred.get("api_version", "2025-10")
        url = f"https://{self.cred['shop']}.myshopify.com/admin/api/{version}/graphql.json"
        headers = {"X-Shopify-Access-Token": self.cred["access_token"]}
        q = f"updated_at:>'{since.strftime('%Y-%m-%dT%H:%M:%SZ')}'"
        cursor, result = None, []
        with httpx.Client(timeout=60) as client:
            while True:
                r = client.post(url, headers=headers,
                                json={"query": QUERY, "variables": {"cursor": cursor, "q": q}})
                r.raise_for_status()
                body = r.json()
                if body.get("errors"):
                    raise RuntimeError(f"Shopify: {body['errors']}")
                data = body["data"]["orders"]
                for o in data["nodes"]:
                    a = o.get("shippingAddress") or {}
                    money = o["totalPriceSet"]["shopMoney"]
                    result.append(NOrder(
                        external_id=o["name"],  # z. B. #1001
                        order_date=parse_dt(o["createdAt"]),
                        channel_status=f"{o['displayFinancialStatus']}/{o['displayFulfillmentStatus']}",
                        total=float(money["amount"]), currency=money["currencyCode"],
                        buyer_name=(o.get("customer") or {}).get("displayName", "") or a.get("name", ""),
                        buyer_email=o.get("email") or "",
                        ship_name=a.get("name", "") or "", ship_company=a.get("company") or "",
                        ship_street=a.get("address1") or "", ship_street2=a.get("address2") or "",
                        ship_zip=a.get("zip") or "", ship_city=a.get("city") or "",
                        ship_country=a.get("countryCodeV2") or "DE", ship_phone=a.get("phone") or "",
                        cancelled=bool(o.get("cancelledAt")),
                        shipped=o["displayFulfillmentStatus"] == "FULFILLED",
                        in_store=(o.get("sourceName") or "").lower() == "pos",
                        items=[NItem(sku=i.get("sku") or "", title=i["title"], quantity=i["quantity"],
                                     external_item_id=i.get("id", ""),
                                     unit_price=float(i["originalUnitPriceSet"]["shopMoney"]["amount"]))
                               for i in o["lineItems"]["nodes"]],
                        raw=o,
                    ))
                if not data["pageInfo"]["hasNextPage"]:
                    break
                cursor = data["pageInfo"]["endCursor"]
        return result

    def push_stock(self, quantities, listings):
        """Bestand je SKU (verfügbare Menge am Lagerort). Optional location_id in den Zugangsdaten."""
        res = {}
        with httpx.Client(timeout=60) as client:
            loc = self.cred.get("location_id")
            if not loc:
                loc = self._gql(client, "{ locations(first: 1) { nodes { id } } }", {})["locations"]["nodes"][0]["id"]
            items = []
            for sku, qty in quantities.items():
                q = 'query($q: String) { productVariants(first: 5, query: $q) { nodes { sku inventoryItem { id } } } }'
                nodes = self._gql(client, q, {"q": f"sku:'{sku}'"})["productVariants"]["nodes"]
                match = [n for n in nodes if n.get("sku") == sku]
                if not match:
                    res[sku] = "Shopify: SKU nicht gefunden"
                    continue
                for n in match:
                    items.append((sku, n["inventoryItem"]["id"], int(qty)))
            for i in range(0, len(items), 100):
                chunk = items[i:i + 100]
                m = """mutation($input: InventorySetQuantitiesInput!) {
                  inventorySetQuantities(input: $input) { userErrors { field message } } }"""
                out = self._gql(client, m, {"input": {
                    "name": "available", "reason": "correction", "ignoreCompareQuantity": True,
                    "quantities": [{"inventoryItemId": inv, "locationId": loc, "quantity": q} for _, inv, q in chunk]}})
                errs = out["inventorySetQuantities"]["userErrors"]
                for sku, _, _ in chunk:
                    res[sku] = f"Shopify: {errs}" if errs else None
        return res
