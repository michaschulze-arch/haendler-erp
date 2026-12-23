# Händler-ERP – Anleitung: Bestellungen, Versand, Inhalte, Lager, Einkauf und Rechnungen

Ruft alle 10 Minuten die Bestellungen aller Firmen und Konten ab (Amazon, Shopify,
eBay, OTTO) und zeigt sie in einer Weboberfläche. Dazu gibt es ein erstes Lager:
Artikel werden automatisch angelegt, Sie können Bestand, Mindestbestand,
Nachbestellmenge und Lieferant eintragen.

Stufe 2: DHL-Labels (mehrere DHL-Konten, pro Firma getrennt), Sammeldruck als
eine PDF, Storno, und automatische Meldung der Trackingnummer an Amazon, eBay,
OTTO und Shopify.

**Parallelbetrieb:** Solange Sie keine Labels in der neuen Software erstellen,
ändert sie bei den Marktplätzen nichts. Bestellungen, die Billbee oder Tricoma
schon versendet haben, erkennt sie beim Abruf und setzt sie auf „Versendet“.
Damit wird nichts doppelt verschickt.

## 1. Server vorbereiten (einmalig)

Voraussetzung: Linux-Server (Ubuntu/Debian) mit SSH-Zugang.

```bash
# Docker installieren
curl -fsSL https://get.docker.com | sh

# Projekt hochladen (vom Mac aus, im Ordner mit der ZIP-Datei)
scp haendler-erp.zip root@IHR-SERVER:/opt/
ssh root@IHR-SERVER
cd /opt && apt install -y unzip && unzip haendler-erp.zip && cd haendler-erp
```

## Schnellweg: ein Befehl statt Schritt 2 und 3

```bash
git clone https://github.com/michaschulze-arch/haendler-erp.git && cd haendler-erp
bash scripts/einrichten.sh erp.ihre-domain.de "Ihre Firma GmbH"
```

Erzeugt sichere Passwörter, startet die Software mit HTTPS, schaltet „Label + Rechnung in
einem Klick“ ein und richtet die stündliche Sicherung ein. Danach weiter bei Schritt 4.

## 2. Einrichten

```bash
cp .env.example .env
nano .env                    # DB_PASSWORD auf ein langes Zufallspasswort setzen

cp config.example.yaml config.yaml
nano config.yaml             # Web-Passwort ändern, Konten eintragen
chmod 600 config.yaml .env

docker compose up -d --build
docker compose logs -f app   # Protokoll ansehen (Strg+C beendet nur die Anzeige)
```

Die Oberfläche läuft dann auf dem Server unter `http://127.0.0.1:8000`.

## 3. Von außen erreichbar machen (mit HTTPS)

Legen Sie eine Subdomain an, z. B. `erp.ihre-domain.de`, die per DNS-A-Eintrag
auf die IP Ihres Servers zeigt. Dann:

```bash
apt install -y caddy
echo 'erp.ihre-domain.de {
    reverse_proxy 127.0.0.1:8000
}' > /etc/caddy/Caddyfile
systemctl reload caddy
```

Caddy holt das HTTPS-Zertifikat automatisch. Anmeldung mit Benutzer und
Passwort aus `config.yaml`.

### Anmeldung in zwei Schritten

Beim ersten Anmelden zeigt die Software einen QR-Code für eine Authenticator-App und danach
acht Ersatzcodes. Bitte beides sofort erledigen, sobald der Server läuft. Ist das Handy weg und
sind die Ersatzcodes verloren:
`docker compose exec app python -m app.cli 2fa-zuruecksetzen --benutzer admin`

## 4. Konten eintragen – am einfachsten in der Oberfläche

Unter **Einstellungen** richten Sie alles per Formular ein:
- **Verkaufskanäle:** „Neuen Kanal verbinden“ → Amazon, eBay, OTTO oder Shopify und Firma wählen. Zu jedem Kanal steht dabei, wo es die Zugangsdaten gibt. „Speichern und Verbindung testen“ prüft den Zugang sofort.
- **DHL:** Konten je Firma mit API-Key, Systembenutzer, Abrechnungsnummern und Absender.
- **Firmendaten:** Adresse, USt-IdNr., Steuernummer, Rechnungs-Fußzeile, Mailserver (mit Testmail) und DATEV.
- **Zahlungsarten im Shop:** Vorkasse mit Bankdaten, PayPal und Stripe zum Anhaken.

Zugangsdaten werden verschlüsselt in der Datenbank gespeichert. Der Schlüssel dafür ist `secret` in config.yaml, deshalb **diesen Wert nie ändern**. Gespeicherte Passwörter werden nicht wieder angezeigt. Bleibt ein Passwortfeld leer, bleibt der bisherige Wert erhalten.

Alternativ (für Fortgeschrittene) lassen sich Konten auch direkt in `config.yaml` eintragen:

In `config.yaml` gibt es pro Firma eine Liste `accounts`. Jedes Konto bekommt
einen eindeutigen Kurznamen (`key`). Neue Konten zuerst mit `active: false`
eintragen, Zugangsdaten ergänzen, dann auf `true` setzen und neu starten:

```bash
docker compose restart app
```

Unter **Abruf** sehen Sie für jedes Konto, ob es geklappt hat, oder die
Fehlermeldung.

### Amazon (pro Verkäuferkonto)
1. Seller Central → Apps und Services → **Apps entwickeln**. Beim ersten Mal
   das Entwicklerprofil ausfüllen und „private Entwicklung für eigenes Konto“ wählen.
2. Rollen anfordern: **Bestellungen** (Inventory and Order Tracking) und
   **Direkt-an-Verbraucher-Versand** (für Namen und Adressen, nötig für DHL-Labels).
   Die Freigabe dauert einige Tage.
3. App anlegen → **LWA-Anmeldedaten** zeigen `client_id` und `client_secret`.
4. Bei der App **Autorisieren** klicken → ergibt den `refresh_token`.

Bei mehreren Amazon-Konten wiederholen Sie Schritt 4 in jedem Konto oder legen
dort jeweils eine eigene App an.

### Shopify
1. [Dev Dashboard](https://dev.shopify.com) → App erstellen.
2. Admin-API-Rechte: `read_orders`, `write_orders`, `read_merchant_managed_fulfillment_orders`,
   `write_merchant_managed_fulfillment_orders`, `write_files`. Für Inhalte und Bestand zusätzlich
   `read_products`, `write_products`, `read_inventory`, `write_inventory`, `read_locations`.
3. Version veröffentlichen und die App im eigenen Shop installieren.
4. Unter **Settings** Client-ID und Client-Secret kopieren (`client_id`, `client_secret`).
   App und Shop müssen in derselben Shopify-Organisation liegen.

Eine früher im Shop-Admin angelegte App läuft mit ihrem Token (`access_token`) weiter.

**Belege an die Bestellung hängen** (`invoice_delivery: shopify_upload` oder
`email+shopify_upload`): Rechnung und Lieferschein werden unter „Dateien“ hochgeladen und
als Metafelder `erp.rechnung` und `erp.lieferschein` mit der Bestellung verknüpft.
Achtung: Dateien bei Shopify sind für jeden abrufbar, der den Link kennt, und die Belege
enthalten Kundenadressen.

### Kaufland, About You, JTL
Einstellungen → Verkaufskanäle → „Neuen Kanal verbinden“; die Hinweise stehen beim Formular.
Jeder Kanal lässt sich mehrfach verbinden (z. B. drei Amazon-Konten).
- **Kaufland:** Client Key und Secret Key aus dem Seller Portal.
- **About You:** API-Schlüssel. Für jede Versandmeldung muss die Retouren-Sendungsnummer als Notiz
  `Retoure: <Nummer>` an der Bestellung stehen.
- **JTL-Wawi / JTL-Shop:** Lizenz „JTL-Wawi API“, Server und Wawi-Rechner per VPN verbinden, dann
  `docker compose exec app python -m app.cli jtl-registrieren --url http://<rechner>:<port>`.

### Lager
Unter **Artikel & Lager → Lagerjournal** steht jede Bestandsänderung (Versand, Ladenverkauf, Retoure, Wareneingang,
Korrektur, Import), dazu der Warenwert zum Einkaufspreis und ein CSV-Export für die Buchhaltung.

Für alles, was bald ausgeht (Lieferzeit des Lieferanten + 14 Tage), legt das System stündlich
**Bestellentwürfe** unter **Einkauf** bereit. Gesendet wird erst auf Ihren Klick. Ein von Ihnen
bearbeiteter Entwurf wird nicht mehr automatisch verändert.

### Zahlungen und Storno
- **Zahlungen:** Kontoauszug als CAMT.053 hochladen; passende Vorkasse-Bestellungen werden bezahlt gesetzt.
- **Stornieren und erstatten** (eigener Shop, vor dem Versand): erstattet PayPal/Stripe und erstellt die
  Rechnungskorrektur. Bei Vorkasse selbst zurücküberweisen. Marktplatz-Bestellungen beim Marktplatz erstatten.

### eBay
developer.ebay.com → Konto anlegen → **Production Keyset** (`client_id`,
`client_secret`) → „User Tokens“ → OAuth-Token für Ihr Verkäuferkonto erzeugen
→ `refresh_token` (18 Monate gültig).

### OTTO
OTTO-Partner-Portal → Schnittstellen/API → Zugangsdaten anlegen. **Hinweis:**
Dieser Teil ist noch nicht mit echtem Zugang getestet. Schicken Sie mir beim
ersten Test die Fehlermeldung von der Seite „Abruf“, dann passe ich ihn an.

### Temu (Local Seller EU)
1. Auf https://partner-eu.temu.com ein Partner-Konto anlegen und als Partnertyp
   **„Self-developed applications seller“** wählen (lässt sich später nicht ändern).
2. Mit dem **Haupt-Konto** Ihres Temu Seller Centers verknüpfen („You are a local seller“).
3. App anlegen, Rechte für Bestellungen, Versand und Artikel/Bestand wählen und den
   Sicherheits-Fragebogen ausfüllen. Bei der IP-Adresse die **IP Ihres Servers** eintragen.
4. Nach der Freigabe durch Temu: App Key und App Secret aus der Partner Platform, den
   Access Token aus dem Seller Center (Systemverwaltung → Autorisierung) im ERP eintragen.

Das ERP holt die Bestellungen, meldet die DHL-Sendungsnummer und gleicht den Bestand ab.
Bei Temu muss im Angebot die **Artikelnummer (SKU) dieselbe wie im ERP** sein. Noch nicht
mit echtem Zugang getestet – bitte die erste Fehlermeldung von der Seite „Abruf“ schicken.

### Shopware 5 (z. B. sockenshoppen.de)
Shopware-Backend → Einstellungen → Benutzerverwaltung → Benutzer (z. B. „erp“) anlegen →
„API-Zugang“ anhaken → API-Schlüssel kopieren. Im ERP Shop-Adresse, Benutzer und Schlüssel
eintragen. Vorkasse-Bestellungen kommen erst, wenn in Shopware der Zahlungseingang gebucht
ist. Nach dem Versand setzt das ERP den Status „komplett ausgeliefert“ samt Sendungsnummer.

**Umstieg von Billbee auf direkte Anbindung:** Im Billbee-Konto im ERP unter „Diese Kanäle
NICHT über Billbee holen“ den Kanal eintragen (z. B. `Shopware, Temu`). Kommt eine Bestellung
trotzdem doppelt, erkennt das ERP das an der Bestellnummer und bearbeitet sie nur einmal.

## 5. DHL einrichten (pro DHL-Konto)

1. **developer.dhl.com**: Konto anlegen → „Create App“ → API **Parcel DE Shipping
   (Post & Parcel Germany)** hinzufügen. Ein **API-Key** reicht für alle Ihre
   DHL-Konten.
2. **Testen ohne Kosten:** In `config.yaml` steht beim DHL-Konto `sandbox: true`
   mit den Testzugangsdaten von DHL. Nur den API-Key eintragen, dann können Sie
   Labels zum Ausprobieren erstellen. Diese Labels sind ungültig und kosten nichts.
3. **Echtbetrieb:** Im DHL Geschäftskundenportal (geschaeftskunden.dhl.de) unter
   Benutzerverwaltung einen **Systembenutzer** anlegen. Dessen Name und Passwort
   kommen in `user`/`password`. Die **Abrechnungsnummern** (14-stellig, je Produkt)
   finden Sie unter Vertragsdaten. Dann `sandbox: false` setzen.
4. Absenderadresse (`shipper`) pro Konto eintragen.
5. Für jedes weitere DHL-Konto einen weiteren Eintrag unter `dhl:` bei der
   passenden Firma anlegen. Standard ist das erste DHL-Konto der Firma. Mit
   `dhl: <key>` beim Verkaufskonto legen Sie ein anderes fest.

### So läuft der Versand

1. **Bestellungen → Offen:** Bestellungen anhaken → **DHL-Labels für Auswahl erstellen**.
2. Es öffnet sich eine Seite mit **einer PDF für alle Labels** zum Drucken.
   Bestellungen mit Fehlern, etwa einer falschen PLZ, stehen darunter mit der
   Meldung von DHL. Adresse korrigieren Sie in der Bestellung, dort das Label
   einzeln erstellen (mit Wahl von DHL-Konto, Produkt und Gewicht).
3. Der Bestand wird beim Erstellen des Labels abgebucht und beim Storno zurückgebucht.
4. Beim nächsten Abruf (höchstens 10 Minuten) wird die Trackingnummer an den
   Marktplatz gemeldet. Die Bestellung steht dann auf **Versendet**. Ein Label
   lässt sich nur stornieren, solange es noch nicht gemeldet ist.
5. **Gewicht:** Unter **Lager** pro Artikel das Versandgewicht in Gramm eintragen.
   Fehlt es, nimmt die Software `default_weight_g` aus der config.
6. **Packstation und Postfiliale** werden erkannt, wenn die Adresse z. B.
   „Packstation 123“ und die Postnummer enthält.

**Hinweis Amazon Prime (verkäuferseitig):** Diese Bestellungen müssen über
Amazons „Versand kaufen“ laufen. Die Software zeigt sie mit „Prime“ an. Bitte
dafür weiter den bisherigen Weg nutzen, bis wir das einbauen.

## 6. Artikel, Lieferanten und Einkauf

**Artikel übernehmen:** Unter **Artikel & Lager → Artikel importieren** eine CSV
hochladen. Das kann ein Export aus Billbee, JTL, Tricoma oder Shopify sein, oder
eine Lieferantenliste. Die Spalten werden an der Überschrift erkannt: SKU,
Bezeichnung, EAN, Marke, Produktgruppe, Bestand, Mindestbestand,
Nachbestellmenge, Gewicht, Lieferant, Lieferanten-Artikelnummer und
Einkaufspreis. Sie sehen zuerst eine **Vorschau**. Gespeichert wird erst nach
„Jetzt übernehmen“. Den Bestand vorhandener Artikel überschreibt der Import nur,
wenn Sie das ausdrücklich anhaken. Unbekannte Lieferanten legt er automatisch an.

**Lieferanten:** Beliebig viele, jeweils mit Bestell-E-Mail und Lieferzeit.

**Einkauf – es wird nie automatisch bestellt:**
1. Unter **Einkauf** stehen die Bestellvorschläge: Artikel, bei denen
   verfügbarer Bestand plus schon bestellte Menge den Mindestbestand erreicht,
   gruppiert nach Firma und Lieferant.
2. **Entwurf anlegen** erzeugt nur einen Entwurf. Mengen ändern, Artikel
   hinzufügen, Hinweis schreiben, PDF-Vorschau ansehen.
3. **Prüfen und senden** zeigt eine Bestätigungsseite mit Empfänger und allen
   Positionen. Erst wenn Sie das Häkchen setzen und auf „Jetzt senden“ klicken,
   geht die Bestellung als E-Mail mit PDF raus (deutsch/englisch, mit Ihrer
   und der Lieferanten-Artikelnummer). Sie bekommen eine Kopie.
4. Wenn die Ware kommt: in der Bestellung **Wareneingang buchen**. Der Bestand
   steigt, Teillieferungen gehen auch.

Für den Mailversand pro Firma `email`, `address` und `smtp` in `config.yaml`
eintragen (siehe Beispiel).

## 7. Rechnungen

- Pro Verkaufskonto in `config.yaml`: `invoices: true/false`. Standard ist ja,
  bei OTTO nein. `invoice_delivery` legt fest, wie die Rechnung zum Kunden kommt:
  `amazon_upload` (Standard bei Amazon), `email` (Standard bei Shops und eBay)
  oder `keine`.
- Pro Firma unter `invoice:` die Pflichtangaben eintragen: Adresse, USt-IdNr.,
  Steuernummer, Fußzeile mit Geschäftsführer, HRB und Bank.
- Rechnungen erstellen Sie in der Bestellung oder für mehrere Bestellungen auf
  einmal (anhaken → „Rechnungen erstellen“). Mit `invoice_on_label: true` entsteht
  die Rechnung automatisch mit dem DHL-Label, mit `invoice_auto_deliver: true`
  wird sie danach automatisch zugestellt.
- **Nummern:** fortlaufend pro Firma und Jahr, z. B. RE-SCHU-2026-00001.
- **Steuer:** Deutschland 19 %. EU-Privatkunden zahlen den Steuersatz des
  Lieferlandes (OSS, abschaltbar mit `oss: false`). Für Lieferungen außerhalb der
  EU gibt es eine steuerfreie Ausfuhrlieferung mit Hinweis. Versandkosten und
  Rabatte ergeben sich aus der Bestellsumme.
- **E-Rechnung:** Jedes PDF enthält die E-Rechnung im Format ZUGFeRD/Factur-X
  (EN 16931). Damit ist die E-Rechnungspflicht für Geschäftskunden abgedeckt.
- **Unveränderbar (GoBD):** Rechnungen werden schreibgeschützt mit Prüfsumme
  archiviert und nie geändert oder gelöscht. Bei Fehlern unter **Rechnungen →
  Stornieren** eine Rechnungskorrektur erstellen (RK-…), danach eine neue Rechnung.
- **Amazon-Upload** braucht in der SP-API-App die Rolle „Steuerrechnungen“
  (Tax Invoicing). Er ist noch nicht mit echtem Zugang getestet.
- **Bitte vor dem Echtbetrieb** eine Probe-Rechnung mit Ihrem Steuerbüro abstimmen.

## 7a. Buchhaltung: Monatspaket für das Steuerbüro

Unter **Buchhaltung** Firma und Monat wählen. Standard ist der Vormonat. Sie
sehen die Summen nach Land und Steuersatz. **Monatspaket herunterladen** liefert
eine ZIP-Datei mit:

- **EXTF_Buchungsstapel…csv**: DATEV-Import (Buchungsstapel) aller Rechnungen.
  Korrekturen sind als Gegenbuchung enthalten.
- **Rechnungsausgangsbuch…csv**: alle Rechnungen mit Netto, Steuer, Brutto,
  Land, Kanal und der Prüfsumme der PDFs
- **OSS-Uebersicht…csv**: Summen je Lieferland und Steuersatz für die OSS-Meldung
- **Rechnungen/**: alle PDFs des Monats mit eingebetteter E-Rechnung

Pro Firma in `config.yaml` unter `datev:` Berater- und Mandantennummer,
Kontenrahmen (SKR03/04) und die Konten eintragen. **Bitte die Kontenzuordnung
einmal mit dem Steuerbüro abstimmen.** Die Standardkonten sind ein Vorschlag:
SKR03 8400 Inland, 8320 EU-OSS, 8120 Ausfuhr, Debitor 10000. Je EU-Land und je
Verkaufskonto lassen sich eigene Konten festlegen.

## 8. Inhalte & Angebote (Titel, Bullet Points, Bilder, Bildbeschreibungen)

1. **Inhalte & Angebote → Jetzt abrufen** liest alle Angebote eines Kontos. Bei
   Amazon sind das Titel, Bullet Points, Beschreibung, Keywords und Bilder. Bei
   Shopify sind es Titel, Beschreibung, SEO-Texte, Bilder und Bildbeschreibungen.
2. Angebot öffnen: links bearbeiten, rechts sehen Sie den aktuellen Stand beim
   Kanal. Zeichengrenzen werden live gezählt.
3. **Entwurf speichern** ändert noch nichts beim Kanal.
4. **Prüfen lassen**: Die Software prüft Zeichengrenzen und Bildadressen. Bei
   Amazon kommt eine Vorabprüfung durch Amazon dazu, ohne dass etwas geändert wird.
5. **Jetzt übertragen** erst nach Häkchen zur Bestätigung.
6. **Stamm-Inhalt:** Beim Artikel (Artikel & Lager → Artikel öffnen) pflegen Sie
   Texte und Bilder einmal und übernehmen sie als Entwurf in alle verknüpften
   Angebote. Jeder Kanal bekommt nur die Felder, die er kennt. Prüfen und
   übertragen Sie danach je Angebot.

Hinweise: Amazon übernimmt Änderungen nur, wenn Sie für das Produkt
Markeninhaber sind oder Amazon Ihren Beitrag akzeptiert. Die Meldungen von Amazon
stehen im Angebot. Amazon braucht dafür `seller_id` und die App-Rolle
„Produktauflistung“. Bilder müssen über eine öffentliche https-Adresse
erreichbar sein. Für eBay und OTTO ist die Inhaltspflege noch nicht eingebaut.

## 8a. Bestandsabgleich an alle Kanäle

Gemeldet wird pro Konto: **Bestand − offene Bestellungen aller Kanäle − Puffer**,
mindestens 0. Bestellungen auf einem Kanal senken damit sofort den Bestand auf
allen anderen.

Sicherungen, damit nie versehentlich Angebote offline gehen:
1. Pro Konto in `config.yaml` gilt `stock_sync: aus | vorschau | an`. Standard ist **aus**.
2. Gemeldet werden nur Artikel mit dem Haken **„Bestand an Kanäle melden“**
   (Artikel öffnen). Beim CSV-Import mit Bestandsspalte wird er automatisch gesetzt.
3. Gesendet wird nur, wenn sich eine Menge geändert hat.

Empfohlener Start: Konto auf `vorschau` stellen. Unter **Bestandsabgleich** die
Mengen prüfen und einmal von Hand senden (Häkchen zur Bestätigung). Erst wenn
alles stimmt, auf `an` stellen. Dann läuft der Abgleich nach jedem Abruf
automatisch, also alle 10 Minuten.

**Wichtig:** Schalten Sie vorher den Bestandsabgleich in Billbee, JTL und Tricoma
für dieses Konto ab. Sonst überschreiben sich die Systeme gegenseitig.

Hinweise je Kanal: Amazon braucht `seller_id`. Shopify meldet an den ersten
Lagerort, oder an `location_id` aus den Zugangsdaten. Bei eBay müssen die
Angebote mit SKU angelegt sein. OTTO ist noch nicht mit echtem Zugang getestet.

## 8b. Sendungsverfolgung für Ihre Kunden

Unter `https://ihre-adresse/sendung` können Kunden ohne Anmeldung mit
Bestellnummer und Postleitzahl den Status ihrer Bestellung sehen. Jede Bestellung
hat außerdem einen geschützten Direktlink (in der Bestellung: „Sendungsseite für
den Kunden“). Wenn `public_url` in `config.yaml` gesetzt ist, bekommen
Shopify-Kunden in der Versandbestätigung diesen Link statt des DHL-Links.

Schutz: Ohne passende Postleitzahl oder signierten Link sieht niemand eine
Bestellung. Wiederholte Fehlversuche werden gebremst. Seiten mit Bestelldaten
sind für Suchmaschinen gesperrt. Die Verwaltungsoberfläche bleibt
passwortgeschützt.

Für den Reverse-Proxy (Caddy) muss nur `/sendung` öffentlich erreichbar sein.
Alles andere ist ohnehin mit Passwort geschützt.

## 8c. Eigener Shop

Ein Shop gehört zu einer Firma und ist zugleich ein Verkaufskonto. Bestellungen
erscheinen in der Bestellliste und laufen wie alle anderen durch Versand,
Rechnung, Bestand und Buchhaltung.

1. **Anlegen** in `config.yaml` bei der Firma unter `shops:`: Name, Domain, Farbe,
   Versandländer mit Kosten und die Zahlungsarten (siehe Beispiel). Neu starten.
2. **Eigene Domain:** Den DNS-Eintrag auf den Server legen und die Domain in Caddy
   eintragen:
   ```
   www.mein-shop.de, mein-shop.de {
       reverse_proxy 127.0.0.1:8000
   }
   ```
   Über die Shop-Domain ist nur der Shop erreichbar, die Verwaltung nicht.
   Ohne Domain gibt es eine Vorschau unter `/shop/<key>/`.
3. **Artikel:** Unter **Eigener Shop** setzen Sie Häkchen und Preis. Texte und
   Bilder pflegen Sie beim Artikel (Stamm-Inhalt, Bilder hochladen). Varianten wie
   Größen entstehen, wenn mehrere Artikel dieselbe „Varianten-Gruppe“ haben.
4. **Rechtstexte:** Impressum, AGB, Datenschutz und Widerrufsbelehrung unter
   **Eigener Shop** eintragen. Ohne diese Texte ist Bestellen gesperrt. Bitte
   rechtssichere Texte verwenden (Rechtstexte-Anbieter oder Anwalt).
5. **Zahlungsarten:**
   - `vorkasse`: Bankdaten eintragen. Sobald das Geld da ist, klicken Sie in der Bestellung auf „Zahlung eingegangen“.
   - `paypal`: `client_id` und `secret` aus developer.paypal.com (erst `sandbox: true` testen).
   - `stripe`: `secret_key` aus dem Stripe-Dashboard. Karte, Apple Pay, Google Pay und Klarna schalten Sie dort frei.
   - Offene Online-Zahlungen werden alle 10 Minuten abgeglichen, nach 48 Stunden storniert.
6. **E-Mails an Kunden:** Bestellbestätigung mit AGB und Widerrufsbelehrung, Mail
   nach Zahlungseingang und Versandmail mit Link auf die Sendungsseite unter Ihrer
   Shop-Domain. Dafür braucht die Firma einen Eintrag `smtp:`.

**Umzug von Shopify:** Unter **Inhalte & Angebote** das Shopify-Konto abrufen, ein
Angebot öffnen und auf **In eigenen Shop übernehmen** klicken. Übernommen werden
Titel, Texte, Preise und Varianten, und die Bilder werden auf Ihren Server
geladen. Die Shopify-Adresse (Handle) bleibt erhalten. Alte Links wie
`/products/…` leiten automatisch weiter, damit Google-Platzierungen nicht
verloren gehen. Shopify erst kündigen, wenn alle Produkte übernommen sind und
die Domain umgestellt ist.

## 9. Neue Marktplätze, Shops und Kassensysteme anschließen

Jede Schnittstelle ist eine einzelne Datei im Ordner `app/connectors/`. Die
Software findet neue Dateien automatisch und erkennt, was der Kanal kann
(Bestellungen, Versandmeldung, Rechnungs-Upload, Inhalte lesen/ändern). Unter
**Abruf & Konten** steht das pro Konto. Für einen neuen Kanal (z. B. Kaufland,
Zalando, WooCommerce oder ein Kassensystem):

1. `app/connectors/_vorlage.py` kopieren, z. B. nach `kaufland.py`.
2. `channel` setzen und die Methoden ausfüllen, die der Kanal kann.
3. In `config.yaml` ein Konto mit `channel: kaufland` eintragen und neu starten.

Datenbank und Oberfläche müssen dafür nicht angepasst werden.

**Stationärer Handel:** Verkäufe über Shopify POS kommen schon heute mit dem
Shopify-Abruf herein. Sie stehen unter „Im Laden verkauft“, ohne Versand, und
der Bestand ist reserviert. Andere Kassensysteme (z. B. SumUp, ready2order,
Lightspeed) lassen sich über denselben Weg anschließen. Die Kasse selbst mit
TSE bleibt dabei das zertifizierte Kassensystem.

## 10. Zugangsdaten

Tragen Sie alle Zugangsdaten **nur in `config.yaml` auf Ihrem Server** ein.
Schicken Sie Passwörter, Tokens oder API-Keys nicht per Chat oder E-Mail. Wenn
etwas nicht klappt, reicht die Fehlermeldung von der Seite **Abruf** oder aus der
Bestellung.

## 11. Updates einspielen

Neue Version entpacken (config.yaml und .env bleiben erhalten), dann:

```bash
docker compose up -d --build
```

## 12. Datensicherung, Reserve-Server und Notfall

**Mehrere Firmen getrennt betreiben:** je Firma ein eigener Server mit eigener Domain, eigenen Passwörtern,
eigenen API-Schlüsseln und eigenem Sicherungsschlüssel. Die Software ist überall dieselbe. So trifft ein
Einbruch nur eine Firma.

**1. Verschlüsseln (einmal je Firma, auf Ihrem eigenen Rechner):** `age-keygen -o erp-schluessel.txt`.
Die Zeile `age1…` auf dem Server in `sicherung-schluessel.pub` speichern. Die Datei `erp-schluessel.txt`
**nie** auf den Hauptserver legen; zweimal sicher aufbewahren (ohne sie ist jede Sicherung wertlos).

**2. Sichern:** läuft mit `einrichten.sh` stündlich (`scripts/sicherung.sh`). Von Hand:
`bash scripts/sicherung.sh`.

**3. Reserve abholen lassen:** Reserve-Server bei einem **anderen Anbieter**, anderes Konto, anderer
SSH-Schlüssel, keine öffentliche Weboberfläche. Dort stündlich per Cron:
`bash scripts/abholen.sh backup@hauptserver:/opt/haendler-erp/sicherung/ /srv/sicherungen/firma1`.
Der Benutzer `backup` braucht nur Leserechte auf den Ordner `sicherung`.

**4. Notfall / Probe:** frischer Ordner aus GitHub, dann
`bash scripts/wiederherstellen.sh <sicherungsdatei> erp-schluessel.txt` und die Hinweise am Ende befolgen.
Einmal im Vierteljahr probieren – eine nie getestete Sicherung ist keine. Bei einer Probe die Software
**nicht** starten, sie würde mit den echten Zugängen arbeiten.

### Notfall-Kopie auf einem Windows-PC (offline)
1. Docker Desktop und age (`winget install FiloSottile.age`) installieren, das Projekt von GitHub in einen
   Ordner je Firma entpacken und **`Notfall-1-Vorbereiten.bat`** ausführen. Danach nach Updates wiederholen.
2. Im Ernstfall oder zur Probe: Sicherungsdatei und Schlüsseldatei zusammen auf **`Notfall-2-Starten.bat`**
   ziehen. Läuft unter http://localhost:8000 und sendet **nichts** nach draußen.
3. Soll der PC die Arbeit übernehmen: **`Notfall-3-Online-nehmen.bat`** (vorher Hauptserver aus, Passwörter neu).

Für eine neuere Sicherung den Ordner frisch anlegen und vorher im alten `docker compose down -v` ausführen
(löscht die Daten dieser Kopie). Je Firma ein eigener Ordner; gleichzeitig nur eine starten (Port 8000).
Die Kopie enthält Kundendaten und Zugänge: Festplatte mit BitLocker verschlüsseln.

### Mehrere Firmen getrennt auf einem Server
Je Firma ein eigener Ordner und eine eigene (Sub-)Domain, damit Daten, Benutzer und Schlüssel getrennt sind:

    git clone <Adresse aus GitHub> /opt/erp/firma1
    cd /opt/erp/firma1 && bash scripts/einrichten.sh erp.firma1.de "Firma 1"

Für die nächste Firma genauso mit `firma2`. Ein Update für alle:
`bash /opt/erp/firma1/scripts/alle-aktualisieren.sh /opt/erp`

### Mitarbeiter und Protokoll
**Einstellungen → Benutzer:** je Mitarbeiter ein eigener Zugang (nie teilen), Admin (alles) oder Mitarbeiter mit den angehakten Bereichen; beim ersten
Anmelden wird die Authenticator-App verbunden. **Protokoll:** wer gerade angemeldet ist und wer wann was geändert hat
(Aufbewahrung 1 Jahr). Informieren Sie Ihre Mitarbeiter über die Protokollierung (Datenschutz).

### Statistik
**Auswertungen → Statistik**: Tag, Woche und Monat im Vergleich zur Vorwoche, zum Vormonat und zum Vorjahr, filterbar
nach Firma, Marktplatz und Shop/Anbindung. Die Suche (z. B. „Cap“ oder eine Artikelnummer)
fasst alle passenden Artikel und Varianten zusammen und listet sie einzeln auf. Damit ein Shop über den Wechsel hinweg zusammenhängt, die neue Anbindung
genauso nennen wie den Shop in Billbee.

### Gewinn
**Auswertungen → Gewinn** stellt die Verkaufserlöse den Einkaufspreisen gegenüber (MwSt., Gebühren und Versand
als Eingabe). Fehlende Einkaufspreise lassen sich dort direkt nachtragen. Unter **Einkaufsplanung** steht der
Einkaufswert der vorgeschlagenen Mengen.

### Alte Verkäufe für die Bestellvorschläge
- **Billbee:** `python -m app.cli billbee-archiv --firma <schlüssel>` und danach `auswertung-aufbauen`.
- **Tricoma, JTL-Wawi:** Verkäufe als CSV ausgeben, unter **Einkaufsplanung → Alte Verkäufe einlesen** hochladen.

## Pflichtangaben, Retourenlabels, Inventur, Warnungen

**Pflichtangaben je Artikel** (Lager → Artikel): Hersteller und ggf. verantwortliche Person in der EU (GPSR),
Material, Pflege, Sicherheitshinweise, Ursprungsland, Zolltarifnummer. Mit dem Haken „auf alle Artikel der Marke“
pflegen Sie jede Marke nur einmal. Im eigenen Shop stehen die Angaben beim Produkt. In andere Kanäle kommen sie
nur als Text in der Beschreibung, wenn Sie den Stamm-Inhalt übernehmen und übertragen. **Die eigenen GPSR-Felder
von Amazon, eBay, Otto und Co. werden noch nicht befüllt** – dafür vorerst „Pflichtangaben als CSV“ (im Lager) nutzen.

**Firmendaten** (Einstellungen → Firma): EORI, LUCID-Nummer, duales System, Verpackungsgewicht je Paket. Diese
Nummern werden gespeichert, aber noch an keine Schnittstelle übergeben. Unter Auswertungen → Verpackungsmengen
steht eine Schätzung je Jahr aus den hier erstellten DHL-Labels.

**DHL-Retourenlabel:** Bei DHL „Retoure“ buchen und in der Entwickler-App die Returns-API freischalten. Im
DHL-Konto den Retourenempfänger eintragen (Name aus dem Geschäftskundenportal, oft „deu“). Dann in der
versendeten Bestellung „Retourenlabel erstellen“ oder per E-Mail senden. Bei About You entsteht es automatisch
mit dem Versandlabel. Nur EU; für die Schweiz usw. braucht es Zollangaben.

**Versand über Amazon kaufen** (Prime): in der Amazon-Bestellung Gewicht und Paketmaße eingeben, Angebot wählen.
Die App braucht dafür die passende Versand-Rolle. Beim ersten echten Label in Seller Central prüfen, dass die
Bestellung als versendet erscheint.

**Inventur** (Lager → Inventur): EAN oder SKU scannen, am Ende „Differenzen buchen“.

**Warnungen:** Fällt ein Abruf, eine Versandmeldung oder die Sicherung aus, kommt höchstens einmal am Tag eine
E-Mail (Einstellungen → Firma → „Warnungen an“; der SMTP-Server muss eingetragen sein). Ist der ganze Server
aus, kann er nicht selbst warnen.

## Was als Nächstes kommt

- Monatlicher Abruf der Marktplatz-Abrechnungen (Amazon, eBay, OTTO, PayPal) ins Monatspaket
- Inhaltspflege für eBay und OTTO, weitere Marktplätze und Kassensysteme
- Verkäuferseitiges Prime (Amazon „Versand kaufen“)

## Wechsel von Billbee

1. **Billbee-Konto anlegen:** Einstellungen → Verkaufskanäle → „Billbee (Übergang)“: API-Schlüssel (vom Billbee-Support), Billbee-Benutzer und API-Passwort eintragen. Das ERP holt dann alle Bestellungen, die noch über Billbee laufen. Rechnungen und Labels bleiben in dieser Phase in Billbee.
2. **Archiv (Pflicht vor der Kündigung – Rechnungen 8 Jahre aufbewahren):**
   ```
   docker compose exec -T app python -m app.cli billbee-archiv --firma schulze --von 2015-01-01
   docker compose exec -T app python -m app.cli billbee-pdfs --firma schulze --test
   ```
   Nach dem Test in Billbee prüfen, dass die Rechnung unverändert ist, dann ohne `--test` alle PDFs holen. Kontrolle im ERP unter „Billbee-Archiv“.
3. **Artikel:** `docker compose exec -T app python -m app.cli billbee-artikel --firma schulze` (Preise bleiben unverändert; `--bestand` übernimmt die Bestände).
4. Kanäle direkt anschließen (Amazon, OTTO, eBay, Shopware, Temu), Parallelbetrieb vergleichen, dann Billbee-Konto im ERP deaktivieren und Billbee kündigen.

