"""Pflichtangaben: auf die Marke übertragen, nichts Gefährliches ins HTML."""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import produktdaten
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
