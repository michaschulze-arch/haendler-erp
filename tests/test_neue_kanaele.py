"""Kaufland, About You, JTL-Wawi (mit nachgebildeten Antworten nach den offiziellen Beschreibungen)."""
import json
from datetime import datetime
from types import SimpleNamespace as NS

import httpx
import pytest

from app.connectors import CONNECTORS
from app.connectors.aboutyou import AboutYouConnector
from app.connectors.jtlwawi import JtlWawiConnector, register
from app.connectors.kaufland import KauflandConnector, sign


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_alle_kanaele_vorhanden():
    assert {"amazon", "shopify", "ebay", "otto", "temu", "kaufland", "aboutyou", "jtlwawi"} <= set(CONNECTORS)


def test_kaufland_signatur_wie_in_der_doku():
    key = "a7d0cb1da1ddbc86c96ee5fedd341b7d8ebfbb2f5c83cfe0909f4e57f05dd403"
    assert sign("POST", "https://sellerapi.kaufland.com/v2/units/", "", 1411055926, key) \
        == "da0b65f51c0716c1d3fa658b7eaf710583630a762a98c9af8e9b392bd9df2e2a"


def test_kaufland_bestellung_und_versand():
    sent = []
    unit = {"id_order_unit": 7, "id_order": "MB1", "status": "need_to_be_sent", "price": 1299, "shipping_rate": 390,
            "id_offer": "S-1", "currency": "EUR"}

    def handler(req):
        url = str(req.url)
        assert req.headers["Shop-Signature"] == sign(req.method, url, req.content.decode(),
                                                     int(req.headers["Shop-Timestamp"]), "g")
        if "/order-units?" in url:
            return httpx.Response(200, json={"data": [unit], "pagination": {"total": 1}})
        if url.endswith("/orders/MB1"):
            return httpx.Response(200, json={"data": {
                "id_order": "MB1", "ts_created_iso": "2026-12-01T10:00:00Z", "order_units": [unit],
                "shipping_address": {"first_name": "Erika", "last_name": "Muster", "street": "Weg",
                                     "house_number": "5", "postcode": "10115", "city": "Berlin", "country": "DE"}}})
        sent.append((req.method, url, json.loads(req.content)))
        return httpx.Response(204)

    c = KauflandConnector({"client_key": "k", "secret_key": "g"}, client=client(handler))
    [o] = c.fetch_orders(datetime(2026, 12, 1))
    assert (o.external_id, o.total, o.ship_street, o.items[0].unit_price) == ("MB1", 16.89, "Weg 5", 12.99)
    c.report_shipment(o, "00340434", datetime.utcnow(), "DHL", "", {})
    assert sent[0][1].endswith("/order-units/7/send") and sent[0][2]["tracking_numbers"] == "00340434"


def test_aboutyou_versand_braucht_retourennummer():
    posted = []

    def handler(req):
        assert req.headers["X-API-Key"] == "p.s"
        path = req.url.path
        if path.endswith("/orders/"):
            return httpx.Response(200, json={"items": [{"order_items": [{"id": 3, "status": "open"}]}], "pagination": {}})
        if path.endswith("/orders/ship"):
            posted.append(json.loads(req.content))
            return httpx.Response(200, json={"batchRequestId": "b"})
        return httpx.Response(200, json={"status": "completed", "items": [{"success": True}]})

    c = AboutYouConnector({"api_key": "p.s", "carrier_key": "DHL_DE"}, client=client(handler))
    order = NS(external_id="A1", ship_country="DE", note="", raw={})
    with pytest.raises(RuntimeError, match="Retouren"):
        c.report_shipment(order, "00340434", datetime.utcnow(), "DHL", "", {})
    assert not posted
    order.note = "Retoure: 00340999999"
    c.report_shipment(order, "00340434", datetime.utcnow(), "DHL", "", {})
    assert posted[0]["items"][0] == {"order_items": [3], "carrier_key": "DHL_DE",
                                     "shipment_tracking_key": "00340434", "return_tracking_key": "00340999999"}


def test_jtlwawi_anmeldung_bestellung_versand():
    calls = []

    def handler(req):
        path = req.url.path.removeprefix("/api/eazybusiness/")
        calls.append((req.method, path))
        if path == "authentication":
            return httpx.Response(201, json={"registrationRequestId": "r1"})
        if path == "authentication/r1":
            return httpx.Response(200, json={"token": {"apiKey": "K"}})
        assert req.headers["Authorization"] == "Wawi K"
        if path == "sales-orders":
            return httpx.Response(200, json={"totalItems": 1, "items": [{
                "id": "u1", "salesOrderNumber": "AU-1", "salesOrderDate": "2026-12-01T10:00:00Z",
                "totalGrossAmount": 16.89, "shipmentAddressLastName": "Muster", "deliveryCompleteStatus": 0}]})
        if path.endswith("line-items"):
            return httpx.Response(200, json=[{"id": "l1", "type": 1, "sKU": "S-1", "name": "Socken", "quantity": 2,
                                              "salesPriceGross": 6.5}, {"type": 2, "name": "Versand"}])
        if path.endswith("delivery-notes"):
            return httpx.Response(200, json={"items": []})
        if path.endswith("deliver"):
            return httpx.Response(201, json={"deliveryNoteIds": ["d1"]})
        return httpx.Response(201, json=[])

    assert register("http://wawi:5883", "c", client=client(handler), log=lambda m: None) == "K"
    c = JtlWawiConnector({"url": "http://wawi:5883", "api_key": "K", "challenge": "c"}, client=client(handler))
    [o] = c.fetch_orders(datetime(2026, 12, 1))
    assert o.external_id == "AU-1" and [(i.sku, i.quantity) for i in o.items] == [("S-1", 2)]
    c.report_shipment(NS(raw=o.raw), "00340434", datetime.utcnow(), "DHL", "", {})
    assert calls[-1] == ("POST", "delivery-notes/d1/packages")
