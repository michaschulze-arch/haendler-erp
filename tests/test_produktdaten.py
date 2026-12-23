"""Pflichtangaben: auf die Marke übertragen, nichts Gefährliches ins HTML."""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import lager, produktdaten
from app.models import Base, Company, Product


def test_marke_uebernehmen_und_escapen():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    c = Company(key="f", name="F")
    s.add(c)
    s.flush()
    a = Product(company_id=c.id, sku="A", brand="M")
    b = Product(company_id=c.id, sku="B", brand="M", compliance={"material": "Wolle"})
    s.add_all([a, b])
    s.commit()
    assert produktdaten.save(s, a, {"hersteller_name": "<script>x</script>", "hersteller_anschrift": "Weg 1",
                                    "hersteller_kontakt": "a@example.org"}, True) == 2
    assert b.compliance["material"] == "Wolle" and not produktdaten.missing(b)
    assert "<script>" not in produktdaten.as_html(b.compliance)
    assert len(produktdaten.blocks([a, b])) == 2


def test_inventur_behaelt_zwischenzeitliche_verkaeufe():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    c = Company(key="f", name="F")
    s.add(c)
    s.flush()
    p = Product(company_id=c.id, sku="A", ean="401", stock=10)
    s.add(p)
    s.commit()
    assert lager.count(s, c.id, "401", 4) is p and lager.count(s, c.id, "A", 4) is p
    assert lager.count(s, c.id, "gibtsnicht") is None
    lager.book(s, p, -1, "Verkauf")
    assert lager.finish_count(s, c.id, "heute") == 1
    assert p.stock == 7 and not lager.open_counts(s, c.id)
