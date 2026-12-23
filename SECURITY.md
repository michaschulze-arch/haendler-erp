# Sicherheit

**Sicherheitslücke gefunden?** Bitte nicht als öffentliches Issue melden, sondern über
„Security → Report a vulnerability“ in diesem Repository. Wir antworten so schnell wie möglich.

## Was die Software schützt
- Verwaltung nur mit Passwort und zweitem Faktor (Code aus einer Authenticator-App); nach 10 Fehlversuchen wird die IP 15 Minuten gesperrt.
- Formulare der Verwaltung nur von der eigenen Seite (Schutz gegen CSRF).
- Schutz-Header (kein Einbetten der Verwaltung in fremde Seiten, kein Zwischenspeichern).
- Zugangsdaten aus der Oberfläche verschlüsselt in der Datenbank.
- Öffentliche Sendungsseite nur mit Bestellnummer + PLZ oder signiertem Link, mit Bremse.
- Hochgeladene Bilder werden geprüft, Produkttexte von aktiven Inhalten (Skripten) befreit.
- Rechnungen schreibgeschützt mit Prüfsumme archiviert.
- Abhängigkeiten werden automatisch auf bekannte Lücken geprüft (Dependabot, Tests bei jedem Push).

## Was Sie als Betreiber tun sollten
- Nur über HTTPS betreiben (Let's Encrypt), starkes Web-Passwort.
- Verwaltung zusätzlich absichern, z. B. Zugriff nur von Ihrer IP oder zusätzlicher Passwortschutz im Webserver.
- Regelmäßig aktualisieren: `git pull && docker compose up -d --build`.
- Tägliche Datensicherung (Datenbank und Ordner `data/`), auch außerhalb des Servers.
