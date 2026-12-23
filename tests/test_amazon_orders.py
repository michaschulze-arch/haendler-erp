"""Amazon Orders API 2026-01-01, Antwort nach Amazons Schnittstellenbeschreibung."""
from datetime import datetime

import httpx

from app.connectors.amazon import AmazonConnector

ORDER = {"orderId": "302-1", "createdTime": "2026-12-20T10:00:00Z", "lastUpdatedTime": "2026-12-20T11:00:00Z",
         "programs": ["PRIME"], "salesChannel": {"channelName": "AMAZON", "marketplaceId": "A1PA6795UKMFR9"},
         "buyer": {"buyerEmail": "x@marketplace.amazon.de"},
         "recipient": {"deliveryAddress": {"name": "Erika Muster", "addressLine1": "Weg 1", "postalCode": "10115",
                                           "city": "Berlin", "countryCode": "DE"}},
         "proceeds": {"grandTotal": {"amount": "23.89", "currencyCode": "EUR"}},
         "fulfillment": {"fulfillmentStatus": "UNSHIPPED", "fulfilledBy": "MERCHANT"},
         "orderItems": [{"orderItemId": "9", "quantityOrdered": 2,
                         "product": {"sellerSku": "S1", "title": "Socken",
                                     "price": {"unitPrice": {"amount": "9.99", "currencyCode": "EUR"}}}}]}


def connector(handler):
    c = AmazonConnector({"client_id": "a", "client_secret": "b", "refresh_token": "c"})
    c.client = httpx.Client(transport=httpx.MockTransport(handler))
    return c


def test_bestellungen_seitenweise_mit_anschrift():
    seen = []

    def handler(req):
        if req.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "t"})
        seen.append(dict(req.url.params))
        assert req.url.path == "/orders/2026-01-01/orders"
        if "paginationToken" not in req.url.params:
            return httpx.Response(200, json={"orders": [ORDER], "pagination": {"nextToken": "n"}})
        return httpx.Response(200, json={"orders": [{**ORDER, "orderId": "302-2",
                                                     "fulfillment": {"fulfillmentStatus": "PENDING"}}]})

    [o] = connector(handler).fetch_orders(datetime(2026, 12, 1))
    assert (o.external_id, o.total, o.is_prime, o.ship_street) == ("302-1", 23.89, True, "Weg 1")
    assert (o.items[0].sku, o.items[0].quantity, o.items[0].unit_price) == ("S1", 2, 9.99)
    assert o.raw["MarketplaceId"] == "A1PA6795UKMFR9" and seen[1]["paginationToken"] == "n"


def test_ohne_recht_auf_kaeuferdaten():
    def handler(req):
        if req.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "t"})
        if "BUYER" in req.url.params["includedData"]:
            return httpx.Response(403, json={"errors": []})
        return httpx.Response(200, json={"orders": [{**ORDER, "recipient": None, "buyer": None}]})

    [o] = connector(handler).fetch_orders(datetime(2026, 12, 1))
    assert o.external_id == "302-1" and o.ship_name == ""
