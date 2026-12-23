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
