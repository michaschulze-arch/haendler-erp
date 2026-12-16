"""Temu, Shopware 5 und der Wechsel von Billbee auf direkte Anbindungen (mit nachgebildeten Antworten)."""
import json
from datetime import datetime
from types import SimpleNamespace as NS

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.connectors import CONNECTORS
from app.connectors.base import NItem, NOrder
from app.connectors.shopware5 import Shopware5Connector
from app.connectors.temu import TemuConnector, sign


def test_temu_signatur_wie_in_der_doku():
    p = {"access_token": "2nifvmpyymvypwmcms5ct4uqqudrwgpmzbcnmkt1jzjkuaf3x56iixym",
         "app_key": "f9d5cc9313893a20d5aa85c654e8f503", "data_type": "JSON", "sendType": 0, "timestamp": 1711009072,
         "type": "bg.logistics.shipment.confirm",
         "sendRequestList": [{"orderSendInfoList": [{"quantity": 1, "orderSn": "211-21905473070712792",
                                                     "parentOrderSn": "PO-211-21905452099192792",
                                                     "goodsId": 601099548666279, "skuId": 17592352673534}],
                              "carrierId": "699272611", "trackingNumber": "270324232756"}]}
    assert sign("c7e0a1a63542be4de3cb5488f9fba8149e8fc290", p) == "4CCF219942D4180C6DDA3CE36C1B838F"


def _temu(handler):
    return TemuConnector({"app_key": "k", "app_secret": "s", "access_token": "t"},
                         client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_temu_bestellung_versand_bestand():
    sent = []

    def handler(req):
        b = json.loads(req.content)
        sent.append(b)
        assert str(req.url).startswith("https://openapi-b-eu.temu.com") and b["sign"] == sign("s", {k: v for k, v in b.items() if k != "sign"})
        t = b["type"]
        if t == "bg.order.list.v2.get":
            res = {"totalItemNum": 1, "pageItems": [{"parentOrderMap": {"parentOrderSn": "PO-1", "parentOrderStatus": 2,
                                                                         "regionId": 76, "parentOrderTime": 1765000000},
                                                      "orderList": [{"orderSn": "O-1", "goodsId": 11, "skuId": 22, "quantity": 2,
                                                                     "goodsName": "Diabetikersocken", "spec": "39-42",
                                                                     "productList": [{"extCode": "ML-100"}]}]}]}
        elif t == "bg.order.amount.query":
            res = {"parentOrderMap": {"customerPaid": {"amount": 25.9, "currency": "EUR"}},
                   "orderList": [{"orderSn": "O-1", "unitRetailPriceVatIncl": {"amount": 12.95}}]}
        elif t == "bg.order.decryptshippinginfo.get":
            res = {"receiptName": "Erika Muster", "addressLine1": "Hauptstr. 5", "postCode": "10115",
                   "regionName3": "Berlin", "mobile": "0170"}
        elif t == "bg.logistics.companies.get":
            res = [{"logisticsServiceProviderId": 5, "logisticsServiceProviderName": "DHL Express"},
                   {"logisticsServiceProviderId": 7, "logisticsServiceProviderName": "DHL"}]
        elif t == "temu.local.sku.list.retrieve":
            res = {"skuList": [{"outSkuSn": "ML-100", "goodsId": "11", "skuId": "22"}]}
        else:
            res = {"skuStockEditStatusInfoList": [{"skuId": 22, "stockEditStatus": True}]}
        return httpx.Response(200, json={"success": True, "result": res})

    c = _temu(handler)
    [o] = c.fetch_orders(datetime(2026, 12, 1))
    assert (o.external_id, o.total, o.ship_name, o.ship_zip, o.ship_country) == ("PO-1", 25.9, "Erika Muster", "10115", "DE")
    assert o.items[0].sku == "ML-100" and o.items[0].quantity == 2 and o.items[0].unit_price == 12.95
    c.report_shipment(o, "00340434", datetime.utcnow(), "DHL", "", {})
    conf = sent[-1]
    assert conf["type"] == "bg.logistics.shipment.v2.confirm" and conf["sendRequestList"][0]["carrierId"] == 7
    assert conf["sendRequestList"][0]["orderSendInfoList"] == [{"parentOrderSn": "PO-1", "orderSn": "O-1",
                                                                 "goodsId": 11, "skuId": 22, "quantity": 2}]
    assert c.push_stock({"ML-100": 5, "FEHLT": 1}, {})["ML-100"] is None
    assert sent[-1]["skuStockTargetList"] == [{"skuId": 22, "stockTarget": 5}]


def test_shopware5_bestellungen_und_versand():
    puts = []
    order = {"id": 9, "number": "20512", "orderTime": "2026-12-15T10:00:00+0100", "invoiceAmount": 29.85,
             "invoiceShipping": 4.95, "orderStatusId": 0, "paymentStatusId": 12, "payment": {"name": "paypal"},
             "customer": {"email": "k@example.de"},
             "billing": {"firstName": "Max", "lastName": "Muster", "country": {"iso": "DE"}},
             "shipping": {"firstName": "Max", "lastName": "Muster", "street": "Weg 1", "zipCode": "20095",
                          "city": "Hamburg", "country": {"iso": "AT"}},
             "details": [{"id": 1, "articleNumber": "ML-100", "articleName": "Socken", "quantity": 2, "price": 12.45, "mode": 0},
                         {"id": 2, "articleNumber": "GUT", "articleName": "Gutschein", "quantity": 1, "price": 0, "mode": 2}]}
    unpaid = dict(order, id=10, number="20513", paymentStatusId=17, payment={"name": "prepayment"})

    def handler(req):
        if req.method == "PUT":
            puts.append((req.url.path, json.loads(req.content)))
            return httpx.Response(200, json={"success": True})
        if req.url.path == "/api/orders":
            return httpx.Response(200, json={"success": True, "total": 2, "data": [{"id": 9}, {"id": 10}]})
        oid = int(req.url.path.rsplit("/", 1)[1])
        return httpx.Response(200, json={"success": True, "data": order if oid == 9 else unpaid})

    c = Shopware5Connector({"url": "https://shop.example", "user": "erp", "api_key": "x"},
                           client=httpx.Client(base_url="https://shop.example/api", transport=httpx.MockTransport(handler)))
    [o] = c.fetch_orders(datetime(2026, 12, 14))  # Vorkasse ohne Zahlung bleibt draußen
    assert (o.external_id, o.ship_country, o.buyer_email, o.total) == ("20512", "AT", "k@example.de", 29.85)
    assert [i.sku for i in o.items] == ["ML-100", ""] and o.items[1].unit_price == 4.95
    c.report_shipment(NS(raw=o.raw, external_id="20512"), "00340434", datetime.utcnow(), "DHL", "", {})
    c.push_stock({"ML-100": 3}, {})
    assert puts == [("/api/orders/9", {"orderStatusId": 7, "trackingCode": "00340434"}),
                    ("/api/variants/ML-100", {"inStock": 3})]


def test_neue_kanaele_gefunden():
    assert {"temu", "shopware5"} <= set(CONNECTORS)
    assert set(CONNECTORS["temu"].capabilities()) == {"orders", "shipment", "stock"}


def test_wechsel_von_billbee_ohne_doppelte_bestellung():
    from app import sync
    from app.models import Base, Company, Order
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    with Session(e) as s:
        co = Company(key="schulze", name="Schulze GmbH")
        s.add(co)
        s.flush()

        def n(nr, **kw):
            return NOrder(external_id=nr, order_date=datetime(2026, 12, 15), channel_status="", total=10,
                          items=[NItem(sku="ML-100", title="Socken", quantity=1, unit_price=10)], **kw)
        sync._upsert(s, co, "bb", "billbee", n("20512"))
        sync._upsert(s, co, "bb", "billbee", n("20511", shipped=True))
        sync._upsert(s, co, "sw", "shopware5", n("20512"))
        sync._upsert(s, co, "sw", "shopware5", n("20511"))
        sync._upsert(s, co, "sw", "shopware5", n("20599", shipped=True))
        s.flush()
        st = {(o.account_key, o.external_id): o.status for o in s.scalars(select(Order))}
    assert st[("bb", "20512")] == "storniert" and st[("sw", "20512")] == "neu"
    assert st[("bb", "20511")] == "versendet" and st[("sw", "20511")] == "versendet"
    assert st[("sw", "20599")] == "versendet"  # vorher übersprungen, weil der Status neuer Bestellungen leer war
