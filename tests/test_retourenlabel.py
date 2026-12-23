"""DHL-Retourenlabel: Anfrage und dass ein Abruf die Vermerke nicht überschreibt."""
import base64
from datetime import datetime
from types import SimpleNamespace as NS

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.connectors.base import NOrder
from app.models import Base, Company, Order
from app.shipping import retouren
from app.sync import _upsert


def test_anfrage_und_antwort():
    o = Order(external_id="A-1", ship_name="Erika", ship_street="Weg 5", ship_zip="10115", ship_city="Berlin", ship_country="DE")
    body = retouren.payload(o, "deu", 400)
    assert body["shipper"]["addressHouse"] == "5" and body["shipper"]["country"] == "DEU"

    def handler(req):
        assert req.url.path == "/parcel/de/shipping/returns/v1/orders" and req.headers["dhl-api-key"] == "k"
        return httpx.Response(201, json={"shipmentNo": "R1", "label": {"b64": base64.b64encode(b"%PDF").decode()}})

    dhl = NS(api_key="k", user="u", password="p", sandbox=False)
    assert retouren._request(dhl, body, httpx.MockTransport(handler)) == ("R1", b"%PDF")
    o.ship_country = "CH"
    with pytest.raises(retouren.DhlError):
        retouren.payload(o, "deu", 400)


def test_abruf_behaelt_eigene_vermerke():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    c = Company(key="f", name="F")
    s.add(c)
    s.flush()
    n = NOrder(external_id="1", order_date=datetime(2026, 12, 1), channel_status="", total=0, raw={"neu": 1})
    _upsert(s, c, "a", "amazon", n)
    s.commit()
    o = s.query(Order).one()
    o.raw = {**o.raw, "retoure": {"nummer": "R1"}, "amazon_versand": {"id": "S1"}}
    s.commit()
    _upsert(s, c, "a", "amazon", n, known=True)
    assert o.raw["retoure"]["nummer"] == "R1" and o.raw["amazon_versand"]["id"] == "S1" and o.raw["neu"] == 1
