"""Lagerbuchungen: keine Doppelbuchung, extern Versendetes wird abgebucht."""
from datetime import datetime

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.connectors.base import NItem, NOrder
from app.lager import set_order_booked
from app.models import Base, Company, Order, Product, StockMovement
from app.sync import _upsert


def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    c = Company(key="f", name="F")
    s.add(c)
    s.flush()
    p = Product(company_id=c.id, sku="S1", name="Socke", stock=10)
    s.add(p)
    s.flush()
    return s, c, p


def order(ext, **kw):
    return NOrder(external_id=ext, order_date=datetime(2026, 12, 1), channel_status="x", total=10, currency="EUR",
                  buyer_name="A", items=[NItem(sku="S1", title="Socke", quantity=2, unit_price=5)], **kw)


def test_extern_versendet_und_ladenverkauf_werden_einmal_abgebucht():
    s, c, p = db()
    _upsert(s, c, "a", "shopify", order("1"), known=True)
    for _ in range(2):
        _upsert(s, c, "a", "shopify", order("1", shipped=True), known=True)
    assert p.stock == 8
    _upsert(s, c, "a", "shopify", order("2", in_store=True), known=True)
    assert p.stock == 6


def test_erster_abruf_bucht_alte_verkaeufe_nicht_ab():
    s, c, p = db()
    _upsert(s, c, "a", "shopify", order("1", shipped=True))
    _upsert(s, c, "a", "shopify", order("2", in_store=True))
    assert p.stock == 10


def test_buchen_und_zurueck_mit_journal():
    s, c, p = db()
    _upsert(s, c, "a", "shopify", order("1"), known=True)
    s.flush()
    o = s.scalar(select(Order))
    for booked in (True, True, False, False):
        set_order_booked(s, o, booked, "Test")
    s.flush()
    assert p.stock == 10 and [m.qty for m in s.scalars(select(StockMovement).order_by(StockMovement.id))] == [-2, 2]


def test_bestellentwurf_liegt_bereit_und_verdoppelt_sich_nicht():
    from app import purchasing
    from app.models import PurchaseOrder, Supplier
    s, c, p = db()
    sup = Supplier(name="L", email="l@example.org", lead_time_days=10)
    s.add(sup)
    s.flush()
    p.supplier_id, p.stock, p.min_stock = sup.id, 3, 5
    s.commit()
    assert purchasing.refresh_auto_drafts(s) == 1
    assert purchasing.refresh_auto_drafts(s) == 1
    [po] = s.scalars(select(PurchaseOrder)).all()
    assert po.status == "entwurf" and po.auto and po.items[0].qty_ordered == 10
    p.stock = 500
    s.commit()
    assert purchasing.refresh_auto_drafts(s) == 0 and not s.scalars(select(PurchaseOrder)).all()


def test_alte_verkaeufe_werden_nicht_doppelt_gezaehlt():
    from app import verkaufsimport
    s, c, p = db()
    csv = "Datum;Auftragsnummer;Artikelnummer;Menge\n01.11.2026;A1;S1;3\n01.11.2026;A1;S2;1\nfalsch;A2;S1;1\n"
    assert verkaufsimport.importieren(s, c.id, csv) == {"neu": 2, "doppelt": 0, "unlesbar": 1}
    assert verkaufsimport.importieren(s, c.id, csv)["neu"] == 0 and p.stock == 10


def test_offline_sperrt_verbindungen_nach_draussen():
    import socket

    import pytest

    from app import offline
    offline.sperren()
    try:
        with pytest.raises(OSError, match="Offline"):
            socket.create_connection(("api.example.com", 443), timeout=1)
        assert socket.getaddrinfo("127.0.0.1", 80)
    finally:
        offline.freigeben()


def test_gewinn_rechnet_netto_minus_einkauf_und_meldet_fehlende_preise():
    from app import auswertung
    from app.models import SalesLine
    s, c, p = db()
    p.purchase_price = 4
    s.add(Product(company_id=c.id, sku="S2", name="ohne EK"))
    for sku, gross in (("S1", 23.8), ("S2", 10.0)):
        s.add(SalesLine(company_id=c.id, day=datetime(2026, 12, 1), sku=sku, qty=2, gross=gross, order_ref="1"))
    s.commit()
    r = auswertung.profit(s, datetime(2026, 11, 1), datetime(2027, 1, 1), c.id, vat=19, fee=10, shipping=3)
    assert round(r["summe"]["gewinn"], 2) == round(20 - 8 - 2.38 - 3, 2)
    assert r["nicht_gerechnet"] == 10 and [m["sku"] for m in r["ohne_ek"]] == ["S2"]


def test_statistik_vergleicht_mit_vorwoche_und_vorjahr():
    from app import auswertung
    from app.models import SalesLine
    s, c, p = db()
    now = datetime(2026, 12, 23, 12)
    for day, gross, shop in ((datetime(2026, 12, 23, 9), 100, "a"), (datetime(2026, 12, 16, 9), 50, "a"),
                             (datetime(2025, 12, 24, 9), 40, "b"), (datetime(2025, 12, 24, 18), 999, "b")):
        s.add(SalesLine(company_id=c.id, day=day, gross=gross, qty=1, platform="Amazon", shop=shop))
    s.commit()
    r = auswertung.statistics(s, "tag", c.id, now=now)
    heute = r["kacheln"][0]
    assert heute["wert"] == 100 and [v for _, v in heute["vergleiche"]] == [50, 40]
    assert len(r["punkte"]) == 30 and len(auswertung.statistics(s, "monat", c.id, now=now)["punkte"]) == 12
    assert auswertung.statistics(s, "tag", c.id, shops=["b"], now=now)["kacheln"][0]["wert"] == 0


def test_statistik_suche_fasst_varianten_zusammen():
    from app import auswertung
    from app.models import SalesLine
    s, c, p = db()
    s.add(Product(company_id=c.id, sku="CAP", name="Baseball Cappy"))
    for sku in ("CAP-rot", "CAP-blau"):
        s.add(Product(company_id=c.id, sku=sku, name=sku, parent_sku="CAP"))
    now = datetime(2026, 12, 23, 12)
    for sku, qty in (("CAP-rot", 2), ("CAP-blau", 3), ("S1", 7)):
        s.add(SalesLine(company_id=c.id, day=datetime(2026, 12, 22), sku=sku, qty=qty, gross=qty * 10, title="x"))
    s.commit()
    r = auswertung.statistics(s, "tag", c.id, now=now, search="cappy")
    assert r["stueck"] == 5 and len(r["artikel"]) == 2 and sum(a["jetzt"] for a in r["artikel"]) == 50
