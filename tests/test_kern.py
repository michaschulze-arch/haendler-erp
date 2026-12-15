"""Grundlegende Tests: Steuer, Rechnungssummen, Adressen, Import, Schnittstellen."""
from decimal import Decimal
from types import SimpleNamespace as NS

from app import importer
from app.connectors import CONNECTORS
from app.invoicing import build_lines, tax_for
from app.shipping.dhl import build_consignee, split_street


def test_steuersaetze():
    assert tax_for("DE", {})[0] == Decimal("19")
    assert tax_for("AT", {})[0] == Decimal("20")
    assert tax_for("AT", {"oss": False})[0] == Decimal("19")
    rate, cat, note = tax_for("CH", {})
    assert rate == 0 and cat == "G" and "Ausfuhr" in note


def test_rechnungssummen_stimmen_exakt():
    o = NS(items=[NS(sku="A", title="A", unit_price=19.95, quantity=2),
                  NS(sku="B", title="B", unit_price=16.90, quantity=1)], total=61.75)
    lines, taxes, net, tax, gross = build_lines(o, Decimal("19"))
    assert gross == Decimal("61.75")
    assert net + tax == gross
    assert sum(Decimal(l["net"]) for l in lines) == net
    assert lines[-1]["title"] == "Versandkosten"


def test_rabatt_zeile():
    o = NS(items=[NS(sku="A", title="A", unit_price=20, quantity=1)], total=15)
    lines, *_ , gross = build_lines(o, Decimal("19"))
    assert lines[-1]["title"] == "Rabatt" and gross == Decimal("15.00")


def test_strasse_und_packstation():
    assert split_street("Musterstraße 12a") == ("Musterstraße", "12a")
    assert split_street("12 Rue de la Paix") == ("Rue de la Paix", "12")
    o = NS(ship_name="Max", buyer_name="", ship_street="Packstation 123", ship_street2="12345678",
           ship_company="", ship_zip="12345", ship_city="Musterstadt", ship_country="DE",
           buyer_email="", ship_phone="")
    c = build_consignee(o, False)
    assert c["lockerID"] == 123 and c["postNumber"] == "12345678"


def test_csv_import_erkennt_spalten():
    header, rows = importer.parse("Artikelnummer;Bezeichnung;Gewicht (kg);EK netto\nA1;Socke;0,18;4,35\n")
    m = importer.detect(header)
    recs = importer.records(header, rows, m)
    assert recs == [{"sku": "A1", "name": "Socke", "weight_g": 180, "purchase_price": 4.35}]


def test_schnittstellen_werden_automatisch_gefunden():
    assert {"amazon", "shopify", "ebay", "otto"} <= set(CONNECTORS)
    assert "vorlage" not in CONNECTORS
    assert "listings_write" in CONNECTORS["amazon"].capabilities()


def test_datev_erloskonten():
    from app.accounting import _revenue_account
    a = {"konten": {"inland": "8400", "eu_oss": "8320", "ausfuhr": "8120"}, "oss_konten": {"FR": "8321"}}
    inv = lambda c, r: NS(customer={"country": c}, taxes=[{"rate": r}])
    assert _revenue_account(a, inv("DE", "19")) == "8400"
    assert _revenue_account(a, inv("AT", "20")) == "8320"
    assert _revenue_account(a, inv("FR", "20")) == "8321"
    assert _revenue_account(a, inv("CH", "0")) == "8120"


def test_einstellungen_verschluesselt():
    from app.settings import _fernet, clean
    cfg = NS(secret="test")
    token = _fernet(cfg).encrypt(b'{"x": "geheim"}').decode()
    assert "geheim" not in token and _fernet(cfg).decrypt(token.encode()) == b'{"x": "geheim"}'
    assert clean("BITTE EINTRAGEN") == "" and clean("DE123") == "DE123"


def test_sicherheit():
    from app.security import clean_html, same_origin
    assert "<script" not in clean_html("<p>a</p><script>alert(1)</script>")
    assert "onerror" not in clean_html('<img src="x" onerror="alert(1)">')
    assert "javascript:" not in clean_html('<a href="javascript:alert(1)">x</a>')
    req = lambda path, h: NS(method="POST", scope={"path": path}, headers=h)
    assert not same_origin(req("/versandmeldung", {"host": "erp.x.de"}))
    assert not same_origin(req("/versandmeldung", {"host": "erp.x.de", "origin": "https://evil.com"}))
    assert same_origin(req("/versandmeldung", {"host": "erp.x.de", "origin": "https://erp.x.de"}))
    assert same_origin(req("/sendung", {}))


def test_shop_packs_und_bildnamen():
    from app.shop import pack_unit_price, packs_for, seo_image_url
    sh = NS(packs={"1": 0, "3": 5, "10": 15})
    assert packs_for(sh, NS(name="Business Socken", content={})) == [(1, 0), (3, 5), (10, 15)]
    assert packs_for(sh, NS(name="Sneakersocken 5er-Pack", content={})) == [(1, 0)]
    assert packs_for(sh, NS(name="Socken 6 Paar", content={})) == [(1, 0)]
    assert pack_unit_price(10, 15) == Decimal("8.50")
    h = "0123456789abcdef01234567"
    assert seo_image_url(f"/media/{h}.jpg", "Anzugsocken Schwarz", 1) == f"/media/{h}/anzugsocken-schwarz.jpg"
    assert seo_image_url(f"/media/{h}/alt.jpg", "Füßlinge", 2) == f"/media/{h}/fuesslinge-2.jpg"
    assert seo_image_url("https://cdn.example.com/x.jpg", "x", 1) == "https://cdn.example.com/x.jpg"


def test_ebay_loeschung_challenge(monkeypatch, tmp_path):
    import hashlib, os
    monkeypatch.setenv("EBAY_VERIFICATION_TOKEN", "t" * 40)
    monkeypatch.setenv("EBAY_ENDPOINT_URL", "https://sockenkaufen.de/ebay/konto-loeschung")
    from app.ebay_loeschung import ebay_challenge_response, ebay_deletion_challenge
    want = hashlib.sha256(b"abc123" + b"t" * 40 + b"https://sockenkaufen.de/ebay/konto-loeschung").hexdigest()
    assert ebay_challenge_response("abc123", "t" * 40, "https://sockenkaufen.de/ebay/konto-loeschung") == want
    r = ebay_deletion_challenge("abc123")
    assert r.status_code == 200 and r.media_type == "application/json"
    import json
    assert json.loads(r.body) == {"challengeResponse": want}
    from app.security import PUBLIC_POST
    assert PUBLIC_POST.match("/ebay/konto-loeschung")


def test_shopify_public_import(monkeypatch):
    import httpx
    from app import importer
    data = {"products": [{"title": "Asaka 6er-Pack Sneakersocken", "handle": "asaka-6er", "vendor": "Asaka",
                          "product_type": "Sneakersocken", "tags": ["Bambus"], "body_html": "<p>x</p>",
                          "options": [{"name": "Größe", "values": ["35 - 38"]}, {"name": "Farbe", "values": ["Schwarz"]}],
                          "variants": [{"sku": "SS1206", "price": "24.95", "option1": "35 - 38", "option2": "Schwarz", "grams": 120}],
                          "images": [{"src": "https://cdn.shopify.com/a.jpg", "alt": None}]},
                         {"title": "Fremd", "handle": "f", "vendor": "Andere", "variants": [{"sku": "X"}]}]}
    calls = []
    real = httpx.Client

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, json=data if req.url.params.get("page") == "1" else {"products": []})
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler)))
    out = importer.fetch_shopify_public("sockstock.net", "", ["asaka"])
    assert len(out) == 1 and out[0]["variants"]["nodes"][0]["selectedOptions"][1]["value"] == "Schwarz"
    assert out[0]["media"]["nodes"][0]["image"]["url"].endswith("a.jpg") and "products.json" in calls[0]
