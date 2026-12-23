# Datenschutz und Aufbewahrung – Arbeitsvorlage

Keine Rechtsberatung und keine Zertifizierung. Bitte mit Datenschutzbeauftragtem bzw. Anwalt (DSGVO) und
Steuerberater (GoBD) prüfen und je Firma ausfüllen.

## Was gespeichert wird
| Daten | Zweck | Aufbewahrung |
|---|---|---|
| Name, Anschrift, E-Mail, Telefon zur Bestellung | Versand, Rückfragen | bis Zweck erfüllt (siehe Löschfrist) |
| Rechnungen und Korrekturen | Steuerrecht | 8 Jahre |
| Bücher, Jahresabschlüsse, Verfahrensdokumentation | Steuerrecht | 10 Jahre |
| Geschäftsbriefe (auch E-Mails dazu) | Handelsrecht | 6 Jahre |
| Benutzer und Protokoll | Sicherheit, Nachvollziehbarkeit | 1 Jahr |

## Löschfrist einstellen (config.yaml)
Ohne Eintrag wird **nichts** automatisch gelöscht. Beispiel:

    kundendaten_loeschen_tage:
      amazon: 30      # Amazon verlangt in seiner Datenschutzrichtlinie Löschung 30 Tage nach Zustellung
      alle: 180

Die Frist läuft ab Versand. Gelöscht wird unwiderruflich (Anschrift, E-Mail, Label). Rechnungen bleiben.
Nicht erfasst: das Billbee-Archiv, Sicherungen (laufen nach 30 bzw. 90 Tagen aus) und Daten bei Marktplätzen.

## Auskunft und Löschung
Unter **Datenschutz** suchen, Auskunft herunterladen bzw. Kundendaten löschen. Antwortfrist: ein Monat.

## Technische und organisatorische Maßnahmen (Art. 32)
Vorhanden: HTTPS, Anmeldung mit zweitem Faktor, Rollen, Protokoll, Sperre nach Fehlversuchen, verschlüsselte
Zugangsdaten und Sicherungen, getrennte Reserve.
Noch zu erledigen beim Betrieb: Festplatten verschlüsseln, Server aktuell halten, SSH nur mit Schlüssel,
Firewall, Zugänge beim Ausscheiden sofort löschen, Wiederherstellung regelmäßig proben.

## Verträge und Verzeichnis
- Auftragsverarbeitung (Art. 28): Server-Anbieter (Haupt und Reserve), E-Mail-Anbieter.
- Empfänger ins Verarbeitungsverzeichnis (Art. 30): DHL, Marktplätze, Zahlungsanbieter, Steuerberater.
- Datenschutzerklärung der eigenen Shops anpassen.
- Mitarbeiter über das Protokoll informieren (mit Betriebsrat: Zustimmung nötig).

## GoBD: noch zu schreiben
Verfahrensdokumentation je Firma: Weg eines Auftrags vom Eingang bis zum Beleg, wer darf was, Nummernkreise,
Unveränderbarkeit der Rechnungen (Schreibschutz und Prüfsumme), Sicherung und Wiederherstellung.
