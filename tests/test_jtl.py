"""JTL-Wawi-Anbindung mit nachgebildeten Antworten der JTL-API (Version 2)."""
import json
from datetime import datetime

import httpx

from app.connectors import CONNECTORS
from app.connectors.jtl import JtlConnector, register_onprem

ORDER = {"id": "a1", "salesOrderNumber": "AU-1001", "externalSalesOrderNumber": "302-555", "salesOrderDate": "2026-12-15T09:00:00Z",
         "deliveryStatus": 1, "isCancelled": False, "totalGrossAmount": 29.85, "currencyIso": "EUR",
         "salesChannelName": "Kaufland", "billingAddressFirstName": "Max", "billingAddressLastName": "Muster",
         "billingAddressEmailAddress": "k@example.de", "shipmentAddressFirstName": "Max", "shipmentAddressLastName": "Muster",
         "shipmentAddressStreet": "Weg 1", "shipmentAddressPostalCode": "20095", "shipmentAddressCity": "Hamburg",
         "shipmentAddressCountryIso": "AT"}
LINES = [{"id": "l1", "sKU": "ML-100", "name": "Socken", "type": 1, "quantity": 2.0, "salesPriceGross": 12.45},
         {"id": "l2", "sKU": "", "name": "Versand", "type": 2, "quantity": 1, "salesPriceNet": 4.16, "taxRate": 19},
         {"id": "l3", "sKU": "", "name": "Gutschein", "type": 3, "quantity": 1, "salesPriceGross": -5}]


def _paged(items):
    return {"totalItems": len(items), "pageNumber": 1, "pageSize": 100, "items": items, "totalPages": 1, "hasNextPage": False}


def test_jtl_gefunden():
    assert set(CONNECTORS["jtl"].capabilities()) == {"orders", "stock"}


def test_jtl_cloud_auftraege_und_bestand():
    calls = []

    def handler(req):
        calls.append(req)
        p = req.url.path
        if req.url.host == "id.jtl-cloud.com":
            assert req.headers["authorization"].startswith("Basic ")
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3599, "token_type": "Bearer"})
        assert req.headers["authorization"] == "Bearer tok" and req.headers["x-tenant-id"] == "t-1"
        assert req.headers["x-appid"] and req.headers["x-appversion"]
        if p == "/erp/v2/sales-orders":
            if "salesOrderDateAfter" in req.url.params:
                return httpx.Response(200, json=_paged([ORDER, dict(ORDER, id="a2", salesChannelName="Amazon DE")]))
            if "lastShippingDateAfter" in req.url.params:  # derselbe Auftrag nochmals – darf nur einmal kommen
                return httpx.Response(200, json=_paged([ORDER]))
            return httpx.Response(404, json={"errorCode": 404})
        if p == "/erp/v2/sales-orders/a1/line-items":
            return httpx.Response(200, json=LINES)
        if p == "/erp/v2/items":
            return httpx.Response(200, json=_paged([{"id": "i1", "sKU": "ML-100"}, {"id": "i2", "sKU": "ML-200"}]))
        if p == "/erp/v2/stocks" and req.method == "GET":
            q = 5 if req.url.params["itemId"] == "i1" else 2
            return httpx.Response(200, json=_paged([{"itemId": req.url.params["itemId"], "warehouseId": "w1", "quantityTotal": q}]))
        if p == "/erp/v2/stocks" and req.method == "POST":
            return httpx.Response(201, json={})
        raise AssertionError(p)

    cred = {"client_id": "c", "client_secret": "s", "tenant_id": "t-1", "lager_id": "w1", "ohne_kanaele": "Amazon"}
    c = JtlConnector(cred, client=httpx.Client(base_url="https://api.jtl-cloud.com/erp", transport=httpx.MockTransport(handler)))
    [o] = c.fetch_orders(datetime(2026, 12, 14))
    assert (o.external_id, o.ship_country, o.buyer_email, o.total, o.shipped, o.cancelled) == \
        ("302-555", "AT", "k@example.de", 29.85, False, False)
    assert [(i.sku, i.quantity, i.unit_price) for i in o.items] == [("ML-100", 2, 12.45), ("", 1, 4.95)]
    assert sum(1 for r in calls if r.url.host == "id.jtl-cloud.com") == 1  # Token wird wiederverwendet

    res = c.push_stock({"ML-100": 3, "ML-200": 2, "FEHLT": 1}, {})
    assert res["ML-100"] is None and res["ML-200"] is None and "nicht" in res["FEHLT"]
    posts = [json.loads(r.content) for r in calls if r.method == "POST" and r.url.path == "/erp/v2/stocks"]
    assert posts == [{"warehouseId": "w1", "itemId": "i1", "quantity": -2, "comment": "Bestandsabgleich Händler-ERP"}]


def test_jtl_lokal_versendet_und_storniert():
    def handler(req):
        assert req.headers["authorization"] == "Wawi key-1"
        if req.url.path.endswith("/v2/sales-orders"):
            return httpx.Response(200, json=_paged([dict(ORDER, deliveryStatus=5),
                                                    dict(ORDER, id="a3", externalSalesOrderNumber="", salesOrderNumber="AU-3", isCancelled=True)]))
        return httpx.Response(200, json=LINES[:1])

    c = JtlConnector({"url": "http://wawi:5883/api/eazybusiness", "api_key": "key-1"},
                     client=httpx.Client(base_url="http://wawi:5883/api/eazybusiness", transport=httpx.MockTransport(handler)))
    a, b = c.fetch_orders(datetime(2026, 12, 14))
    assert (a.shipped, a.cancelled) == (True, False) and (b.external_id, b.cancelled, b.shipped) == ("AU-3", True, False)
    assert c.push_stock({"ML-100": 1}, {})["ML-100"].startswith("Keine Lager-ID")


def test_jtl_app_registrierung():
    state = {"n": 0}

    def handler(req):
        assert req.headers["x-challengecode"]
        if req.method == "POST":
            return httpx.Response(200, json={"AppId": "HaendlerERP", "RegistrationRequestId": "r-9", "Status": 0})
        state["n"] += 1
        return httpx.Response(200, json={"Status": 1, "Token": {"ApiKey": "neu-123"}})

    key = register_onprem("http://wawi:5883/api/eazybusiness", log=lambda m: None,
                          client=httpx.Client(base_url="http://wawi:5883/api/eazybusiness", transport=httpx.MockTransport(handler)))
    assert key == "neu-123"
