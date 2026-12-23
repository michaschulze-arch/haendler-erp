"""Wer ist angemeldet, wer hat was geändert. Gespeichert werden Zeit, Benutzer, Aktion und IP – nie Eingaben."""
import re
from datetime import datetime, timedelta

from sqlalchemy import delete

from .models import ActivityLog

ONLINE: dict[str, tuple[datetime, str]] = {}  # Benutzer -> (zuletzt aktiv, IP)
KEEP_DAYS = 365

LABELS = [
    (r"/login(/code)?", "Angemeldet"), (r"/logout", "Abgemeldet"),
    (r"/bestellung/\d+/label", "DHL-Label erstellt"), (r"/bestellung/\d+/status", "Bestellstatus geändert"),
    (r"/bestellung/\d+/erstatten", "Storniert und erstattet"), (r"/bestellung/\d+/bezahlt", "Als bezahlt markiert"),
    (r"/bestellung/\d+.*", "Bestellung bearbeitet"), (r"/retoure.*", "Retoure bearbeitet"),
    (r"/lager.*", "Artikel/Lager geändert"), (r"/einkauf/\d+/senden", "Lieferantenbestellung gesendet"),
    (r"/einkauf.*", "Einkauf bearbeitet"), (r"/einstellungen/benutzer.*", "Benutzer geändert"),
    (r"/einstellungen.*", "Einstellungen geändert"), (r"/zahlungen", "Kontoauszug eingelesen"),
    (r"/datenschutz/loeschen", "Kundendaten gelöscht"),
    (r"/rechnung.*", "Rechnung bearbeitet"), (r"/stapel.*", "Stapelverarbeitung"),
]


def label(path: str) -> str:
    return next((text for pattern, text in LABELS if re.fullmatch(pattern, path)), "Änderung")


def add(s, user: str, action: str, path: str, ip: str, ok: bool = True) -> None:
    s.add(ActivityLog(user=user[:80], action=action[:100], path=path[:200], ip=ip[:60], ok=ok))
    s.commit()


def seen(user: str, ip: str) -> None:
    ONLINE[user] = (datetime.utcnow(), ip)


def online(minutes: int = 15) -> list[dict]:
    limit = datetime.utcnow() - timedelta(minutes=minutes)
    return sorted(({"user": u, "seit": t, "ip": ip} for u, (t, ip) in ONLINE.items() if t >= limit),
                  key=lambda r: r["user"])


def cleanup(s) -> None:
    s.execute(delete(ActivityLog).where(ActivityLog.at < datetime.utcnow() - timedelta(days=KEEP_DAYS)))
    s.commit()
