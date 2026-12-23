"""Warnmail bei Störungen: einmal am Tag, nach Behebung wieder."""
from types import SimpleNamespace as NS

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import warnungen
from app.models import Base, SyncState


def test_nur_eine_mail_je_stoerung(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = Session(engine)
    cfg = NS(secret="x", app_name="ERP", public_url="", accounts=[NS(key="a", name="Amazon", company="f", active=True)],
             companies=[NS(key="f", email="chef@example.org", invoice={})])
    s.add(SyncState(account_key="a", last_error="kaputt"))
    s.commit()
    sent = []
    send = lambda cfg, c, to, subject, text: sent.append((to, text))
    assert warnungen.check(cfg, s, tmp_path, send) == 1 and "kaputt" in sent[0][1]
    assert warnungen.check(cfg, s, tmp_path, send) == 0
    s.get(SyncState, "a").last_error = None
    s.commit()
    warnungen.check(cfg, s, tmp_path, send)
    s.get(SyncState, "a").last_error = "wieder"
    s.commit()
    assert warnungen.check(cfg, s, tmp_path, send) == 1
