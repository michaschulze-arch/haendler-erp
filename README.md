# Händler-ERP

**Open-Source-Warenwirtschaft für Online-Händler** – Bestellungen, DHL-Versand, Lager, Einkauf, Rechnungen mit E-Rechnung, DATEV-Export und Produktinhalte für Amazon, eBay, OTTO und Shopify in einer Oberfläche. Mehrere Firmen in einer Installation. Selbst gehostet, Ihre Daten bleiben bei Ihnen.

*English summary below.*

![Eigener Shop](docs/screenshots/shop.png)

**Ein Produkt anlegen – und selbst aussuchen, wo es verkauft wird:** im eigenen Shop, bei Amazon, eBay, OTTO oder Shopify. Bestellungen, Versand, Bestand, Rechnungen und Buchhaltung laufen für alle Kanäle an einer Stelle.

> **Ohne Technikkenntnisse starten:** Den [Einrichtungs-Prompt](PROMPT.md) in einen KI-Assistenten kopieren – er führt Sie durch die Einrichtung und schreibt die Konfiguration.

## Funktionen

| Bereich | Was es kann |
|---|---|
| **Eigener Shop** | Startseite, Kategorien, Produktseiten mit Varianten, Warenkorb, Kasse; eigene Domain; SEO (Sitemap, strukturierte Produktdaten); Umzug von Shopify mit Bildern und Weiterleitungen |
| **Zahlungsarten** | Vorkasse, PayPal, Stripe (Karte, Apple Pay, Google Pay, Klarna) – frei wählbar, neue Anbieter als eine Datei in `app/payments/` |
| **Bestellungen** | Automatischer Abruf von Amazon (SP-API), eBay, OTTO, Kaufland, About You, Temu, JTL-Wawi (inkl. JTL-Shop), Shopware 5, Shopify inkl. Shopify POS; erkennt Bestellungen, die andere Systeme schon versendet haben |
| **DHL-Versand** | Labels im Sammeldruck, mehrere DHL-Konten je Firma, Packstation/Postfiliale, Storno, Trackingnummer automatisch an die Marktplätze |
| **Sendungsverfolgung** | Öffentliche, mobile Sendungsseite für Endkunden (Bestellnummer + PLZ oder signierter Link) |
| **Bestandsabgleich** | Verfügbarer Bestand an alle Kanäle, pro Konto aus / Vorschau / automatisch |
| **Lager & Einkauf** | Mindestbestände, Bestellvorschläge, Lieferantenbestellung als PDF per E-Mail – erst nach Bestätigung, Wareneingang |
| **Rechnungen** | Fortlaufende Nummern je Firma, OSS, Ausfuhr, E-Rechnung ZUGFeRD/Factur-X (EN 16931), GoBD-Archiv, Rechnungskorrektur, Amazon-Upload |
| **Buchhaltung** | Monatspaket: DATEV-Buchungsstapel, Rechnungsausgangsbuch, OSS-Übersicht, alle PDFs |
| **Inhalte** | Titel, Bullet Points, Beschreibung, Keywords, Bilder und Bildbeschreibungen abrufen, bearbeiten, prüfen (Amazon-Vorabprüfung) und übertragen; Stamm-Inhalt für alle Kanäle |
| **Import** | Artikel per CSV aus Billbee, JTL, Tricoma, Shopify oder Lieferantenlisten |
| **Erweiterbar** | Neuer Marktplatz oder Kassensystem = eine Datei in `app/connectors/` ([Vorlage](app/connectors/_vorlage.py)) |

<table><tr>
<td><img src="docs/screenshots/uebersicht.png" alt="Übersicht"></td>
<td><img src="docs/screenshots/shop-produkt.png" alt="Produktseite im eigenen Shop"></td>
</tr><tr>
<td><img src="docs/screenshots/bestellungen.png" alt="Bestellungen mit Sammeldruck"></td>
<td><img src="docs/screenshots/inhalte.png" alt="Inhalte bearbeiten"></td>
</tr><tr>
<td><img src="docs/screenshots/buchhaltung.png" alt="Buchhaltung mit DATEV-Monatspaket"></td>
<td><img src="docs/screenshots/sendungsverfolgung.png" alt="Sendungsverfolgung für Kunden" width="260"></td>
</tr></table>


### Shop: Suche, Filter, Sparpakete, Google
- Suche und Filter nach Größe, Farbe und Kategorie direkt auf der Startseite
- Sparpakete (z. B. 1/3/5/10 Paar) mit Rabatt je Paar – unter *Einstellungen → Shop & Google* abhaken
- Google-Merchant-Feed unter `/google-feed.xml`, Search-Console-Bestätigung per Eingabefeld
- Neue Produkttexte und sprechende Bildnamen per JSON (`python -m app.cli texte-import`), alte Adressen leiten per 301 weiter

## In 2 Minuten ausprobieren (Demo)

```bash
git clone https://github.com/michaschulze-arch/haendler-erp.git && cd haendler-erp
echo "DB_PASSWORD=$(openssl rand -hex 16)" > .env
ERP_CONFIG=config.demo.yaml docker compose up -d --build
```

Dann `http://localhost:8000` öffnen, Login **demo / demo**. Den Demo-Shop sehen Sie unter `http://localhost:8000/shop/demo-laden/`. Die Demo nutzt erfundene Bestellungen und Muster-Labels – keine echten Zugangsdaten nötig.

## Echtbetrieb

```bash
cp .env.example .env && cp config.example.yaml config.yaml   # ausfüllen
docker compose up -d --build
```

Schritt-für-Schritt-Anleitung (Server, HTTPS, Zugänge zu Amazon, eBay, OTTO, Shopify, DHL, Rechnungen, DATEV): **[ANLEITUNG.md](ANLEITUNG.md)**

Tests: `pip install -r requirements.txt pytest && pytest`

## English

**Händler-ERP** is a self-hosted, open-source commerce system for German merchants: your own web shop (PayPal, Stripe, bank transfer) plus order import from Amazon, eBay, OTTO and Shopify, DHL label printing with automatic tracking upload, stock sync across channels, purchasing, GoBD-compliant invoices with embedded e-invoices (ZUGFeRD/Factur-X), DATEV export, and listing content editing (titles, bullet points, images, alt texts). Multi-company. The UI is in German. New marketplaces can be added with a single connector file. Try the demo with the commands above (login `demo` / `demo`).

## Mitmachen

Fehler melden und Ideen gern als Issue. Neue Schnittstellen sind besonders willkommen – siehe [Vorlage](app/connectors/_vorlage.py).

## Lizenz

GNU AGPL v3 mit Zusatzbedingung nach § 7(b): Der Hinweis „Powered by sockenshoppen.de“ mit Link muss in der Oberfläche erhalten bleiben. Siehe [LICENSE](LICENSE) und [ZUSATZBEDINGUNGEN.md](ZUSATZBEDINGUNGEN.md).

---

Powered by [sockenshoppen.de](https://sockenshoppen.de)
