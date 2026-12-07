# Händler-ERP

Open-Source-Warenwirtschaft für Online-Händler, mehrere Firmen in einer Installation.
*Open-source order, shipping and inventory management for online merchants (German UI).*

**Funktionen**

- **Bestellungen** von Amazon (SP-API), eBay, OTTO und Shopify automatisch abrufen, auch Verkäufe über Shopify POS
- **DHL-Versand:** Labels im Sammeldruck, mehrere DHL-Konten, Trackingnummer automatisch an die Marktplätze
- **Bestandsabgleich** an Amazon, Shopify, eBay und OTTO (pro Konto aus / Vorschau / automatisch)
- **Lager & Einkauf:** Bestände, Mindestbestände, Bestellvorschläge, Lieferantenbestellungen erst nach Bestätigung, Wareneingang
- **Buchhaltung:** Monatspaket je Firma mit DATEV-Buchungsstapel, Rechnungsausgangsbuch, OSS-Übersicht und PDFs
- **Rechnungen:** fortlaufende Nummern, OSS, E-Rechnung (ZUGFeRD/Factur-X EN 16931), GoBD-Archiv, Rechnungskorrektur
- **Inhalte & Angebote:** Titel, Bullet Points, Beschreibung, Keywords, Bilder und Bildbeschreibungen abrufen, bearbeiten, prüfen und übertragen
- **CSV-Import** von Artikeln (Billbee, JTL, Tricoma, Shopify, Lieferantenlisten)
- **Schnittstellen-Baukasten:** ein neuer Marktplatz = eine Datei in `app/connectors/` (siehe `_vorlage.py`)

**Schnellstart**

```bash
cp .env.example .env && cp config.example.yaml config.yaml   # ausfüllen
docker compose up -d --build
```

Ausführliche Anleitung: [ANLEITUNG.md](ANLEITUNG.md). Tests: `pip install -r requirements.txt pytest && pytest`.

**Lizenz**

GNU AGPL v3 mit Zusatzbedingung nach § 7(b): Der Hinweis „Powered by testament.net“ mit Link muss in der
Oberfläche erhalten bleiben. Siehe [LICENSE](LICENSE) und [ZUSATZBEDINGUNGEN.md](ZUSATZBEDINGUNGEN.md).

Powered by [testament.net](https://testament.net)
