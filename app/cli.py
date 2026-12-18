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
    p4 = sub.add_parser("texte-import", help="Neue Produkttexte, Bildnamen und Varianten-Regeln aus JSON übernehmen")
    p4.add_argument("--firma", required=True)
    p4.add_argument("--datei", required=True)
    p5 = sub.add_parser("shop-import", help="Alle Produkte eines (eigenen) Shopify-Shops über die öffentliche Adresse übernehmen")
    p5.add_argument("--firma", required=True)
    p5.add_argument("--url", required=True, help="z. B. https://sockstock.net")
    p5.add_argument("--kollektion", default="", help="nur diese Kollektion (Handle aus der Adresse)")
    p5.add_argument("--marken", default="", help="nur diese Marken, Komma-getrennt, z. B. Asaka,Max Lindner,Bale")
    p5.add_argument("--ersetzen", action="store_true", help="andere Artikel dieser Marken im Shop ausblenden")
    p5.add_argument("--speichern", action="store_true", help="ohne diesen Schalter wird nur angezeigt, nichts gespeichert")
    p5.add_argument("--json", default="", help="zusätzlich als Produktpaket-Datei speichern")
    sub.add_parser("auswertung-aufbauen", help="Auswertungen aus Billbee-Archiv und Bestellungen neu aufbauen")
    for name, hilfe in [("billbee-archiv", "Alle Billbee-Bestellungen ins Archiv (vor der Kündigung!)"),
                        ("billbee-pdfs", "Rechnungs-PDFs der archivierten Billbee-Bestellungen holen"),
                        ("billbee-artikel", "Artikel aus Billbee übernehmen (ohne Preise)")]:
        p6 = sub.add_parser(name, help=hilfe)
        p6.add_argument("--firma", required=True)
        p6.add_argument("--von", default="2015-01-01", help="ab Datum JJJJ-MM-TT")
        p6.add_argument("--bis", default="")
        p6.add_argument("--test", action="store_true", help="nur eine Rechnung holen und prüfen")
        p6.add_argument("--anzahl", type=int, default=0)
        p6.add_argument("--bestand", action="store_true", help="Bestände aus Billbee übernehmen")
    p7 = sub.add_parser("jtl-anmelden", help="ERP am lokalen JTL-Wawi-API-Server anmelden, gibt den API-Schlüssel aus")
    p7.add_argument("--url", required=True, help="z. B. http://1.2.3.4:5883/api/eazybusiness")
    for name, hilfe in [("jtl-lager", "Lager der JTL-Wawi mit ID anzeigen (für den Bestandsabgleich)"),
                        ("jtl-artikel", "Artikel aus JTL-Wawi übernehmen (ohne Preise)")]:
        p8 = sub.add_parser(name, help=hilfe)
        p8.add_argument("--firma", required=True)
        p8.add_argument("--bestand", action="store_true", help="Bestände aus dem Wawi-Lager (lager_id) übernehmen")
    a = ap.parse_args(argv)

    if a.cmd == "jtl-anmelden":  # braucht weder Datenbank noch Konto
        from .connectors.jtl import register_onprem
        key = register_onprem(a.url, log=lambda m: print(m, flush=True))
        print(f"API-Schlüssel (wird nur jetzt angezeigt!):\n\n  {key}\n\n"
              "Im ERP unter Einstellungen → Verkaufskanäle beim JTL-Konto als „API-Schlüssel“ eintragen.")
        return

    cfg = load_config()
    init_db()
    from .sync import ensure_companies
    from . import settings as einst
    ensure_companies(cfg)
    with SessionLocal() as s:
        einst.apply(cfg, s)  # Einstellungen aus der Oberfläche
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
            res = importer.package_apply(s, company.id, products, laden.save_image, take_stock=a.bestand,
                                         log=lambda m: print(m, flush=True))
        print(f"Fertig: {res['created']} neu, {res['updated']} aktualisiert, {res['images']} Bilder gespeichert.")

    elif a.cmd == "auswertung-aufbauen":
        from . import auswertung as A
        with SessionLocal() as s:
            company_ids = [c.id for c in s.scalars(select(Company)).all()]
            n = sum(A.rebuild_from_archive(s, cid, log=lambda m: print(m, flush=True)) for cid in company_ids)
            n2 = A.refresh_from_orders(s, days=3650)
        print(f"Fertig: {n} Positionen aus dem Billbee-Archiv, {n2} aus ERP-Bestellungen.")

    elif a.cmd.startswith("billbee-"):
        from . import billbee_archiv as bb
        from .connectors.billbee import BillbeeApi
        acc = next((x for x in cfg.accounts if x.channel == "billbee" and x.company == a.firma), None)
        if not acc:
            sys.exit("Kein Billbee-Konto für diese Firma – erst im ERP unter Einstellungen → Verkaufskanäle anlegen.")
        api = BillbeeApi(acc.credentials)
        with SessionLocal() as s:
            company = s.scalar(select(Company).where(Company.key == a.firma))
            log = lambda m: print(m, flush=True)  # noqa: E731
            if a.cmd == "billbee-archiv":
                print(f"Hole alle Bestellungen ab {a.von} … (Billbee erlaubt 2 Anfragen/Sekunde – das dauert)")
                res = bb.archive_orders(api, s, company.id, a.von, a.bis, log)
                print(f"Fertig: {res['neu']} Bestellungen neu archiviert, {res['vorhanden']} waren schon da.")
            elif a.cmd == "billbee-pdfs":
                res = bb.archive_pdfs(api, s, company.id, a.anzahl, a.test, log)
                print(f"Fertig: {res['pdfs']} Rechnungs-PDFs gespeichert, {res['fehler']} Fehler, {res['offen']} offen.")
                if a.test:
                    print("Test: Bitte die Rechnung in Billbee prüfen (Nummer unverändert?), dann ohne --test starten.")
            else:
                res = bb.import_products(api, s, company.id, a.bestand, log)
                print(f"Fertig: {res['neu']} Artikel neu, {res['vorhanden']} vorhandene ergänzt (Preise unverändert).")

    elif a.cmd.startswith("jtl-"):
        from .connectors.jtl import JtlApi, import_products
        acc = next((x for x in cfg.accounts if x.channel == "jtl" and x.company == a.firma), None)
        if not acc:
            sys.exit("Kein JTL-Konto für diese Firma – erst im ERP unter Einstellungen → Verkaufskanäle anlegen.")
        api = JtlApi(acc.credentials)
        if a.cmd == "jtl-lager":
            for w in api.pages("/v2/warehouses"):
                print(f"  {w.get('id')}  {w.get('name') or w.get('description') or ''}")
            print("Die passende ID beim JTL-Konto als „Lager-ID“ eintragen.")
        else:
            lager = str(acc.credentials.get("lager_id") or "")
            if a.bestand and not lager:
                sys.exit("Für --bestand zuerst die Lager-ID beim JTL-Konto eintragen (jtl-lager zeigt sie).")
            with SessionLocal() as s:
                company = s.scalar(select(Company).where(Company.key == a.firma))
                res = import_products(api, s, company.id, a.bestand, lager, log=lambda m: print(m, flush=True))
            print(f"Fertig: {res['neu']} Artikel neu, {res['vorhanden']} vorhandene ergänzt (Preise unverändert).")

    elif a.cmd == "shop-import":
        from collections import Counter
        marken = [m for m in a.marken.split(",") if m.strip()]
        products = importer.fetch_shopify_public(a.url, a.kollektion, marken)
        products = [p for p in products if any(v["sku"] for v in p["variants"]["nodes"])]
        print(f"{len(products)} Produkte, {sum(len(p['variants']['nodes']) for p in products)} Varianten gefunden")
        for (marke, art), n in sorted(Counter((p["vendor"], p["productType"]) for p in products).items()):
            print(f"  {n:>4}  {marke} – {art or '(ohne Art)'}")
        ohne = sum(1 for p in products for v in p["variants"]["nodes"] if not v["sku"])
        if ohne:
            print(f"  Hinweis: {ohne} Varianten ohne Artikelnummer werden übersprungen")
        if a.json:
            Path(a.json).write_text(json.dumps(products, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"Paket gespeichert: {a.json}")
        if not a.speichern:
            print("Nur Anzeige – zum Übernehmen den Befehl mit --speichern wiederholen.")
            return
        with SessionLocal() as s:
            company = s.scalar(select(Company).where(Company.key == a.firma))
            if not company:
                sys.exit(f"Firma '{a.firma}' nicht in config.yaml")
            res = importer.package_apply(s, company.id, products, laden.save_image, log=lambda m: print(m, flush=True))
            hidden = 0
            if a.ersetzen:
                skus = {v["sku"] for p in products for v in p["variants"]["nodes"]}
                norm = lambda b: (b or "").replace("®", "").replace("™", "").strip().lower()  # noqa: E731
                brands = {norm(p["vendor"]) for p in products}
                for p in s.scalars(select(Product).where(Product.company_id == company.id)):
                    if norm(p.brand) in brands and p.sku not in skus and p.shop_visible:
                        p.shop_visible = False
                        hidden += 1
                s.commit()
        print(f"Fertig: {res['created']} neu, {res['updated']} aktualisiert, {res['images']} Bilder gespeichert, "
              f"{hidden} alte Artikel ausgeblendet.")

    elif a.cmd == "texte-import":
        data = json.loads(Path(a.datei).read_text(encoding="utf-8-sig"))
        with SessionLocal() as s:
            company = s.scalar(select(Company).where(Company.key == a.firma))
            if not company:
                sys.exit(f"Firma '{a.firma}' nicht in config.yaml")
            res = laden.apply_texts(s, company.id, data, (cfg.shops[0].key if cfg.shops else ""))
        print(f"Fertig: {res['products']} Produkte mit neuen Texten, {res['hidden']} Varianten ausgeblendet.")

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
            checks = laden.readiness(cfg, s, sh)
        for ok, text, _link in checks:
            print(("  OK   " if ok else "  FEHLT ") + text)
        print("\nBereit für den Start." if all(ok for ok, _, _ in checks) else "\nNoch nicht bereit – siehe FEHLT.")


if __name__ == "__main__":
    main()
