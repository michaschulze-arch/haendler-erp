"""Offline-Betrieb (ERP_OFFLINE=1): Die Kopie auf dem PC darf nichts nach draußen senden.

Sonst würden zwei Systeme Versandmeldungen, Bestände und Mails verschicken. Gesperrt wird die
Namensauflösung für alles außer dem eigenen Rechner; die Datenbank läuft nicht darüber."""
import socket

LOKAL = {None, "", "localhost", "127.0.0.1", "0.0.0.0", "::", "::1"}
_echt = socket.getaddrinfo


def _nur_lokal(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name not in LOKAL:
        raise OSError(f"Offline-Betrieb: Verbindung zu {name} ist gesperrt")
    return _echt(host, *args, **kwargs)


def sperren():
    socket.getaddrinfo = _nur_lokal


def freigeben():
    socket.getaddrinfo = _echt
