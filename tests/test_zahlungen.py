"""Kontoauszug-Abgleich und Storno mit Erstattung."""
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import zahlungen
from app.models import Base, Company, Order

CAMT = """<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt><Stmt>
{}</Stmt></BkToCstmrStmt></Document>"""
ENTRY = """<Ntry><Amt Ccy="EUR">{}</Amt><CdtDbtInd>{}</CdtDbtInd><Sts>BOOK</Sts>
<NtryDtls><TxDtls><RmtInf><Ustrd>{}</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>"""


def db(status="zahlung_offen", **kw):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    c = Company(key="f", name="F")
    s.add(c)
    s.flush()
    from datetime import datetime
    o = Order(company_id=c.id, account_key="shop", channel="shop", external_id="S10001", order_date=datetime(2026, 12, 1),
              status=status, total=19.9, currency="EUR", **kw)
    s.add(o)
    s.commit()
    return s, o


def test_nur_genaue_zahlungen_werden_zugeordnet():
    s, o = db()
    xml = CAMT.format("".join(ENTRY.format(*e) for e in [
        ("19.90", "CRDT", "Bestellung S100012"), ("19.00", "CRDT", "S10001"), ("19.90", "DBIT", "S10001"),
        ("19.90", "CRDT", "Danke S10001")])).encode()
    hits, rest = zahlungen.match(s, zahlungen.parse_camt(xml))
    assert [h[1] for h in hits] == [o.id] and hits[0][0]["text"] == "Danke S10001" and len(rest) == 2


def test_datei_mit_entities_wird_abgelehnt():
    with pytest.raises(zahlungen.ZahlungError):
        zahlungen.parse_camt(b'<!DOCTYPE x [<!ENTITY a "b">]><x/>')


def test_storno_erstattet_genau_einmal(monkeypatch):
    s, o = db(status="neu", payment_method="paypal", channel_status="bezahlt (paypal)", raw={})
    calls = []
    monkeypatch.setattr(zahlungen, "get_provider", lambda *a: NS(refund=lambda order: calls.append(1) or "R1"))
    cfg = NS(shops=[NS(key="shop", payments={"paypal": {}})])
    assert "erstattet" in zahlungen.cancel_order(cfg, s, o.id)
    zahlungen.cancel_order(cfg, s, o.id)
    assert len(calls) == 1 and o.status == "storniert" and o.raw["erstattung"]["referenz"] == "R1"


def test_marktplatz_und_versendete_werden_nicht_erstattet():
    s, o = db(status="versendet")
    with pytest.raises(zahlungen.ZahlungError):
        zahlungen.cancel_order(NS(shops=[]), s, o.id)
