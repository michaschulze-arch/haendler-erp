"""Versand über Amazon: Label auspacken, Angebote sortieren."""
import base64
import gzip
import hashlib

import httpx
import pytest

from app.connectors.amazon import AmazonConnector
from app.shipping.amazon_versand import decode_label


def test_label_auspacken():
    packed = gzip.compress(b"%PDF-1.4 test")
    md5 = base64.b64encode(hashlib.md5(packed).digest()).decode()
    contents = {"Contents": base64.b64encode(packed).decode(), "Checksum": md5, "FileType": "application/pdf"}
    assert decode_label(contents).startswith(b"%PDF")
    with pytest.raises(ValueError):
        decode_label({**contents, "Checksum": "falsch"})


def test_angebote_nach_preis():
    def handler(req):
        if req.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "t"})
        assert req.url.path == "/mfn/v0/eligibleShippingServices"
        offer = lambda i, price: {"ShippingServiceId": i, "Rate": {"Amount": price, "CurrencyCode": "EUR"}}
        return httpx.Response(200, json={"payload": {"ShippingServiceList": [offer("teuer", 7), offer("billig", 4)]}})

    c = AmazonConnector({"client_id": "a", "client_secret": "b", "refresh_token": "c"})
    c.client = httpx.Client(transport=httpx.MockTransport(handler))
    assert [o["id"] for o in c.shipping_services({})] == ["billig", "teuer"]


def test_kaufen_und_stornieren(tmp_path, monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace as NS

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.models import Base, Company, Order, OrderItem, Product
    from app.shipping import amazon_versand, service

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    Session = sessionmaker(engine)
    with Session() as s:
        c = Company(key="f", name="F")
        s.add(c)
        s.flush()
        s.add(Product(company_id=c.id, sku="A", stock=5))
        o = Order(company_id=c.id, account_key="amz", channel="amazon", external_id="302-1", order_date=datetime.utcnow())
        o.items.append(OrderItem(sku="A", external_item_id="9", quantity=2, title="Socken", unit_price=5))
        s.add(o)
        s.commit()
        oid = o.id

    cancelled = []
    packed = gzip.compress(b"%PDF-1.4 x")
    fake = NS(buy_label=lambda d, sid, off: {"ShipmentId": "S1", "TrackingId": "T1",
                                             "Label": {"FileContents": {"Contents": base64.b64encode(packed).decode()}}},
              cancel_shipment=cancelled.append)
    cfg = NS(accounts=[NS(key="amz", company="f", channel="amazon", credentials={})], invoice_on_label=False,
             companies=[NS(key="f", name="F", email="a@example.org", invoice={"street": "Weg 1", "zip": "1", "city": "B"})])
    monkeypatch.setattr(amazon_versand, "SessionLocal", Session)
    monkeypatch.setattr(service, "SessionLocal", Session)
    monkeypatch.setattr(amazon_versand, "get_connector", lambda *a: fake)
    monkeypatch.setattr(service, "get_connector", lambda *a: fake)
    monkeypatch.setattr(amazon_versand, "dhl_for_account", lambda *a: None)
    monkeypatch.setattr(service, "LABEL_DIR", tmp_path)

    amazon_versand.buy(cfg, oid, "dienst", "", 300, 20, 15, 5, "030 1")
    with Session() as s:
        o = s.get(Order, oid)
        assert (o.status, o.tracking_number) == ("label_erstellt", "T1") and o.label_path
        assert s.query(Product).one().stock == 3
    service.cancel_label(cfg, oid)
    with Session() as s:
        assert s.get(Order, oid).status == "neu" and s.query(Product).one().stock == 5
    assert cancelled == ["S1"]
