# Belegabruf – Buchhaltungsunterlagen automatisch abholen

Ergänzung zum Händler-ERP: Während das ERP aus den **eigenen** Rechnungen den DATEV-Export baut,
holt der Belegabruf die **Berichte und Belege der Marktplätze, Shops, Zahlungsanbieter und Banken**
– einmal im Monat, für beliebig viele Firmen und Konten, ordentlich abgelegt für das Steuerbüro:

```
Ablage/
  Muster GmbH/
    2026-11/
      _Status.txt              ← was geklappt hat + Checkliste, was noch von Hand fehlt
      Amazon_Konto-A/          Abrechnung V2, AVTR (Amazon-Originalformat)
      PayPal_Konto-1/          alle Transaktionen + Kontostand Monatsanfang/-ende
      Stripe_Hauptkonto/       Saldenbericht, Auszahlungsabgleich, Einzelbuchungen
      Shopify_Shop-1/          Bestellungen, Erstattungen, Shopify-Payments-Auszahlungen
      Shopware_Shop-2/         Bestellungen mit Steuersätzen, Liefer-/Rechnungsland
      OTTO_Hauptkonto/         Rechnungen + Erstattungen (Liste und jedes PDF)
      eBay_Hauptkonto/         Transaktionen, Auszahlungen
      Billbee_Hauptkonto/      Rechnungsliste, Bestellungen
      Bank_Hausbank/           Kontoumsätze je Konto
```

Alle Zugänge sind **nur lesend**. Das Werkzeug ändert nirgends etwas und kann kein Geld bewegen.

## Unterstützte Quellen

| Quelle | Schnittstelle | Zugang |
|---|---|---|
| Amazon | SP-API (Abrechnung V2, USt-Transaktionsbericht) | Solution Provider Portal → private App → autorisieren |
| PayPal | Transaction Search API | developer.paypal.com → Live-App → „Transaction Search“ |
| Stripe | Reporting API | eingeschränkter Schlüssel (Report Runs + Files lesen) |
| Shopify | Admin GraphQL | Dev-Dashboard-App, Scopes `read_orders`, `read_all_orders`, `read_shopify_payments_payouts` |
| Shopware 5 / 6 | REST-API | SW5: Benutzer mit API-Zugang · SW6: Integration |
| eBay | Sell Finances API | Production-Keyset + Refresh Token (18 Monate) |
| OTTO Market | Receipts v3 | Partner Connect → API-Zugriff → App mit Scope „receipts“ |
| Billbee | Billbee API | API-Schlüssel vom Billbee-Support + API-Passwort |
| tricoma | Import/Export-API | Exportvorlage mit „API Zugriff“ (liefert den Export dieser Vorlage) |
| Banken | FinTS/HBCI | FinTS-Produkt-ID (kostenlose Registrierung bei der Deutschen Kreditwirtschaft), PIN im macOS-Schlüsselbund |

## Einrichtung (macOS)

1. Python 3.10+ installieren (python.org).
2. Diesen Ordner an einen festen, **nicht** synchronisierten Ort legen, z. B. `~/Belegabruf`.
3. `einrichten.command` doppelklicken (beim ersten Mal: Rechtsklick → Öffnen). Das legt eine eigene
   Python-Umgebung an, installiert die Pakete, erzeugt `config.yaml` und plant den Abruf für
   **jeden 3. des Monats, 9:00 Uhr** (launchd; verpasste Läufe werden nach dem Aufwachen nachgeholt).
4. `config.yaml` ausfüllen – nur die Kanäle, die du nutzt (Vorlage: `config.beispiel.yaml`).
   Werte immer **kopieren und einfügen**, nie aus verdeckten Feldern (••••) kopieren.
5. `verbindung-testen.command` doppelklicken → zeigt je Konto „Anmeldung ok“ oder den Fehler.

**Linux/Server:** `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`, dann per cron:
`0 9 3 * * cd /pfad/belegabruf && .venv/bin/python abruf.py` (Bank-Modul: PIN-Ablage ist macOS-spezifisch).

## Startdateien

| Datei | Zweck |
|---|---|
| `jetzt-abrufen.command` | Vormonat für alle aktiven Konten abrufen (wie der Zeitplan) |
| `monate-nachholen.command` | bestimmte Monate nachholen; `MONATE=` und optional `KONTO=` oben in der Datei |
| `verbindung-testen.command` | nur Anmeldung prüfen; optional `KONTO=` für einzelne Konten |
| `bank-einrichten.command` | PIN in den Schlüsselbund legen, TAN-Verfahren wählen, erste Freigabe |
| `shopify-berechtigungen.command` | zeigt, welche Rechte die Shopify-App in jedem Shop wirklich hat |
| `deinstallieren.command` | entfernt nur den Zeitplan |

Kommandozeile: `python abruf.py [--monat 2026-11] [--firma Muster] [--nur paypal,stripe] [--konto PayPal_Konto-1] [--test]`

## Gut zu wissen

- **Originalformate:** Amazon, Stripe und OTTO-PDFs kommen unverändert. Die übrigen Quellen liefern
  API-Daten; daraus entstehen CSV-Dateien (Semikolon, UTF-8, alles als Text) plus Rohdaten als JSON.
  Kurz mit dem Steuerbüro abstimmen.
- **Amazon-Abrechnungen** werden dem Monat zugeordnet, in dem ihr Zeitraum **endet**.
- **Shopify** gibt Bestellungen älter als 60 Tage nur mit `read_all_orders` heraus.
- **Bank:** Freigaben (PSD2, etwa alle 90 Tage) per App mit Decoupled-Verfahren (z. B. SecureGo plus);
  das Skript zeigt eine Mitteilung und wartet bis zu 5 Minuten.
- Bei einem Teilabruf (`--konto`, `--nur`) bleiben die übrigen Einträge in `_Status.txt` erhalten.
- Sicherheit: `config.yaml`, Bank-Zustandsdateien und die Ablage gehören nie ins Git
  (siehe `.gitignore`). Zugangsschlüssel, die versehentlich geteilt wurden (Foto, Chat), neu erzeugen.
