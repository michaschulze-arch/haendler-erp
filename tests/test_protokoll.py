"""Protokoll: Lesbare Aktionen, wer ist angemeldet."""
from app import protokoll


def test_aktionen_und_online():
    assert protokoll.label("/bestellung/5/label") == "DHL-Label erstellt"
    assert protokoll.label("/einstellungen/benutzer") == "Benutzer geändert"
    protokoll.ONLINE.clear()
    protokoll.seen("anna", "1.2.3.4")
    assert [o["user"] for o in protokoll.online()] == ["anna"]


def test_kundendaten_loeschen_behaelt_beleg_und_wird_nicht_neu_eingelesen():
    from datetime import datetime
    from types import SimpleNamespace as NS

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from app import datenschutz
    from app.connectors.base import NOrder
    from app.models import Base, Company, MailLog, Order
    from app.sync import _upsert

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    c = Company(key="f", name="F")
    s.add(c)
    s.flush()
    n = NOrder(external_id="1", order_date=datetime(2026, 1, 1), channel_status="x", total=5, currency="EUR",
               buyer_name="Erika Muster", ship_name="Erika Muster", ship_street="Weg 1", shipped=True)
    _upsert(s, c, "a", "amazon", n)
    s.commit()
    s.add(MailLog(order_id=1, to="e@example.org", subject="Versand"))
    s.commit()
    assert datenschutz.export(s, datenschutz.search(s, "erika"), "erika")["mails"][0]["an"] == "e@example.org"
    assert datenschutz.run_automatic(NS(delete_pii_days={}, accounts=[]), s) == 0
    assert len(datenschutz.search(s, "erika")) == 1
    assert datenschutz.run_automatic(NS(delete_pii_days={"amazon": 30}, accounts=[]), s) == 1
    _upsert(s, c, "a", "amazon", n)
    o = s.scalar(select(Order))
    assert s.scalar(select(MailLog)).to == ""
    assert o.ship_name == "" and o.ship_street == "" and float(o.total) == 5
