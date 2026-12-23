"""Shopify: Anmeldung über das Dev Dashboard und Belege an der Bestellung (mit nachgebildeten Antworten)."""
import json
from types import SimpleNamespace as NS

import httpx

from app.connectors import shopify


def test_token_wird_geholt_wiederverwendet_und_belege_haengen_an_der_bestellung(monkeypatch):
    calls = []

    def handler(req):
        url = str(req.url)
        calls.append(req)
        if url.endswith("/admin/oauth/access_token"):
            assert b"grant_type=client_credentials" in req.content
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 86399})
        if url == "https://upload.example/":
            assert b"%PDF" in req.content and b"abc" in req.content
            return httpx.Response(201)
        assert req.headers["X-Shopify-Access-Token"] == "tok"
        q = json.loads(req.content)["query"]
        if "stagedUploadsCreate" in q:
            data = {"stagedUploadsCreate": {"userErrors": [], "stagedTargets": [{
                "url": "https://upload.example/", "resourceUrl": "https://upload.example/x",
                "parameters": [{"name": "key", "value": "abc"}]}]}}
        elif "fileCreate" in q:
            data = {"fileCreate": {"userErrors": [], "files": [{"id": "gid://shopify/GenericFile/1"}]}}
        else:
            data = {"metafieldsSet": {"userErrors": []}}
        return httpx.Response(200, json={"data": data})

    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler)))
    shopify._TOKENS.clear()
    c = shopify.ShopifyConnector({"shop": "s", "client_id": "i", "client_secret": "g"})
    order = NS(external_id="#1001", raw={"id": "gid://shopify/Order/9"})
    c.upload_invoice(order, "RE-1", b"%PDF-1", False, "1.00", "0.16")
    c.upload_delivery_note(order, b"%PDF-2")
    assert sum(str(r.url).endswith("access_token") for r in calls) == 1
    fields = [json.loads(r.content)["variables"]["m"][0] for r in calls if b"metafieldsSet" in r.content]
    assert [f["key"] for f in fields] == ["rechnung", "lieferschein"]
    assert fields[0]["ownerId"] == "gid://shopify/Order/9"


def test_altes_token_funktioniert_weiter():
    c = shopify.ShopifyConnector({"shop": "s", "access_token": "shpat_alt", "client_id": "", "client_secret": ""})
    assert c._token(None) == "shpat_alt"


def test_zustellung_mailt_nach_uploadfehler_nicht_doppelt(monkeypatch, tmp_path):
    from app import invoicing, packliste

    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF")
    inv = NS(order_id=1, pdf_path=str(pdf), kind="rechnung", number="RE-1", gross=1, tax=0, customer={"email": "a@b.de"},
             emailed_at=None, uploaded_at=None, last_error=None)
    order = NS(id=1, account_key="k")
    cfg = NS(accounts=[NS(key="k", channel="shopify", credentials={}, invoice_delivery="email+shopify_upload")])
    s = NS(scalar=lambda q: inv, get=lambda model, i: order, commit=lambda: None)
    mails, uploads, fail = [], [], [True]

    def upload(*a):
        if fail.pop() if fail else False:
            raise RuntimeError("Shopify nicht erreichbar")
        uploads.append("rechnung")

    monkeypatch.setattr(invoicing, "_send_mail", lambda *a: mails.append(1))
    monkeypatch.setattr(packliste, "delivery_notes", lambda *a: {1: b"%PDF"})
    monkeypatch.setattr("app.connectors.get_connector", lambda *a: NS(
        upload_invoice=upload, upload_delivery_note=lambda *a: uploads.append("lieferschein")))
    try:
        invoicing.deliver(cfg, s, 1)
    except RuntimeError:
        pass
    assert inv.last_error == "Shopify nicht erreichbar" and len(mails) == 1
    invoicing.deliver(cfg, s, 1)
    assert len(mails) == 1 and uploads == ["rechnung", "lieferschein"] and inv.uploaded_at
