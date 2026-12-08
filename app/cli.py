"""Kommandozeile für die Einrichtung (läuft im Container):

  docker compose exec app python -m app.cli paket-import --firma schulze --datei /srv/start/produkte.json
  docker compose exec app python -m app.cli seite --shop sockenkaufen --seite impressum --datei /srv/start/rechtstexte/impressum.html
  docker compose exec app python -m app.cli pruefen --shop sockenkaufen
"""
import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import func, select

from . import importer
from . import shop as laden
from .config import load_config
from .db import SessionLocal, init_db
from .models import Company, Product, ShopPage


def main(argv=None):
    ap = argparse.ArgumentParser(prog="app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("paket-import", help="Produktpaket (JSON) importieren, Bilder auf den Server laden")
    p1.add_argument("--firma", required=True)
    p1.add_argument("--datei", required=True)
    p1.add_argument("--bestand", action="store_true", help="Bestände aus der Datei übernehmen")
    p2 = sub.add_parser("seite", help="Text einer Shop-Seite aus Datei setzen (impressum, agb, datenschutz, widerruf, versand-zahlung, start)")
    p2.add_argument("--shop", required=True)
    p2.add_argument("--seite", required=True)
    p2.add_argument("--datei", required=True)
    p2.add_argument("--titel", default="")
    p3 = sub.add_parser("pruefen", help="Checkliste: ist der Shop bereit?")
    p3.add_argument("--shop", required=True)
    a = ap.parse_args(argv)

    cfg = load_config()
    init_db()
    from .sync import ensure_companies
    ensure_companies(cfg)
    media = Path(__import__("os").environ.get("DATA_DIR", "./data")) / "media"
    laden.setup(cfg, None, media, ("", ""))

    if a.cmd == "paket-import":
        products = json.loads(Path(a.datei).read_text(encoding="utf-8-sig"))
        with SessionLocal() as s:
            company = s.scalar(select(Company).where(Company.key == a.firma))
            if not company:
                sys.exit(f"Firma '{a.firma}' nicht in config.yaml")
            st = importer.package_preview(s, company.id, products)
            print(f"{st['products']} Produkte, {st['variants']} Varianten, {st['images']} Bilder – lade …")
            res = importer.package_apply(s, company.id, products, laden.save_image, take_stock=a.bestand)
        print(f"Fertig: {res['created']} neu, {res['updated']} aktualisiert, {res['images']} Bilder gespeichert.")

    elif a.cmd == "seite":
        laden.shop_by_key(a.shop)
        body = Path(a.datei).read_text(encoding="utf-8-sig")
        if "HIER DEN TEXT EINFÜGEN" in body or not body.strip():
            sys.exit(f"'{a.datei}' enthält noch den Platzhalter – übersprungen (Shop bleibt für Bestellungen gesperrt).")
        with SessionLocal() as s:
            pg = s.get(ShopPage, (a.shop, a.seite)) or ShopPage(shop_key=a.shop, slug=a.seite)
            pg.title = a.titel or pg.title
            pg.body = body
            s.add(pg)
            s.commit()
        print(f"Seite '{a.seite}' gesetzt ({len(body)} Zeichen).")

    elif a.cmd == "pruefen":
        sh = laden.shop_by_key(a.shop)
        with SessionLocal() as s:
            company = s.scalar(select(Company).where(Company.key == sh.company))
            visible = s.scalar(select(func.count()).select_from(Product).where(
                Product.company_id == company.id, Product.shop_visible.is_(True), Product.price > 0)) or 0
            missing = laden.missing_legal(s, sh)
        cc = next(c for c in cfg.companies if c.key == sh.company)

        def filled(v):
            return bool(v) and "BITTE" not in str(v)
        checks = [
            (visible > 0, f"Artikel im Shop: {visible}"),
            (not missing, "Rechtstexte vollständig" if not missing else f"Rechtstexte fehlen: {', '.join(missing)}"),
            (bool(sh.payments), f"Zahlungsarten: {', '.join(sh.payments) or 'keine'}"),
            ("BITTE" not in json.dumps(sh.payments), "Bankdaten für Vorkasse eingetragen" if "BITTE" not in json.dumps(sh.payments) else "Bankdaten für Vorkasse fehlen noch"),
            (filled(cc.smtp.get("host")) and filled(cc.smtp.get("password")),
             "E-Mail-Versand (smtp) eingerichtet" if filled(cc.smtp.get("host")) and filled(cc.smtp.get("password")) else "E-Mail-Versand (smtp) fehlt – ohne ihn bekommen Kunden keine Bestätigung"),
            (filled(cc.invoice.get("vat_id")) and filled(cc.invoice.get("tax_number")),
             "Rechnungsdaten (USt-IdNr., Steuernummer) eingetragen" if filled(cc.invoice.get("vat_id")) and filled(cc.invoice.get("tax_number"))
             else "Rechnungsdaten fehlen (invoice: USt-IdNr., Steuernummer)"),
            (filled(cc.invoice.get("footer")), "Fußzeile (Geschäftsführer, HRB, Bank) ausgefüllt" if filled(cc.invoice.get("footer"))
             else "Fußzeile der Rechnung (Geschäftsführer, HRB, Bank) fehlt"),
            (bool(sh.domain), f"Domain: {sh.domain or 'keine (nur Vorschau)'}"),
        ]
        for ok, text in checks:
            print(("  OK   " if ok else "  FEHLT ") + text)
        print("\nBereit für den Start." if all(ok for ok, _ in checks) else "\nNoch nicht bereit – siehe FEHLT.")


if __name__ == "__main__":
    main()
