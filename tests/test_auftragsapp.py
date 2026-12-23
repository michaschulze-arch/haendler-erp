"""Übergabe an die Auftrags-App: nur bestätigt, nur einmal, Schlüssel nur an die eingetragene Adresse."""
from types import SimpleNamespace as NS

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import auftragsapp as aa
from app.models import Base, Company, PurchaseOrder, PurchaseOrderItem, Supplier
from app.purchasing import PurchaseError

CFG = NS(secret="test")


@pytest.fixture
def s():
    e = create_engine("sqlite://")
    Base.metadata.create_all(e)
    with Session(e) as s:
        s.add_all([Company(id=1, key="muster", name="Muster GmbH"), Supplier(id=1, name="Strickerei")])
        po = PurchaseOrder(id=1, company_id=1, supplier_id=1, number="B1", status="entwurf")
        po.items.append(PurchaseOrderItem(sku="A", name="Socke", ean="", supplier_sku="", unit_price=2.5, qty_ordered=50))
        s.add(po)
        s.commit()
        yield s


def _antwort(monkeypatch, status, body):
    calls = []

    def post(url, **kw):
        calls.append((url, kw))
        return httpx.Response(status, json=body)
    monkeypatch.setattr(aa.httpx, "post", post)
    return calls


def test_nur_mit_bestaetigung_und_nur_einmal(s, monkeypatch):
    calls = _antwort(monkeypatch, 200, {"ok": True, "pfad": "/#o-erp-B1"})
    aa.speichern(CFG, s, "https://app.example.org/", "geheim")
    with pytest.raises(PurchaseError):
        aa.uebergeben(CFG, s, 1, confirmed=False)
    assert not calls
    assert aa.uebergeben(CFG, s, 1, confirmed=True) == "https://app.example.org/#o-erp-B1"
    url, kw = calls[0]
    assert url == "https://app.example.org/api/erp" and kw["follow_redirects"] is False
    assert kw["json"]["positionen"] == [{"sku": "A", "name": "Socke", "ean": "", "groesse": "", "menge": 50}]
    assert "2.5" not in str(kw["json"])  # keine Einkaufspreise
    assert s.get(PurchaseOrder, 1).status == "gesendet"
    with pytest.raises(PurchaseError):
        aa.uebergeben(CFG, s, 1, confirmed=True)


def test_bei_ablehnung_bleibt_der_entwurf(s, monkeypatch):
    _antwort(monkeypatch, 401, {"message": "Der Schlüssel stimmt nicht."})
    aa.speichern(CFG, s, "https://app.example.org", "falsch")
    with pytest.raises(PurchaseError, match="Schlüssel"):
        aa.uebergeben(CFG, s, 1, confirmed=True)
    assert s.get(PurchaseOrder, 1).status == "entwurf"


def test_adresse_nur_https_und_neuer_schluessel(s):
    for url in ("http://app.example.org", "https://app.example.org/x", "https://u:p@app.example.org", "app"):
        with pytest.raises(PurchaseError):
            aa.speichern(CFG, s, url, "geheim")
    aa.speichern(CFG, s, "https://app.example.org", "geheim")
    with pytest.raises(PurchaseError):
        aa.speichern(CFG, s, "https://andere.example.org", "")
