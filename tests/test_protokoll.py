"""Protokoll: Lesbare Aktionen, wer ist angemeldet."""
from app import protokoll


def test_aktionen_und_online():
    assert protokoll.label("/bestellung/5/label") == "DHL-Label erstellt"
    assert protokoll.label("/einstellungen/benutzer") == "Benutzer geändert"
    protokoll.ONLINE.clear()
    protokoll.seen("anna", "1.2.3.4")
    assert [o["user"] for o in protokoll.online()] == ["anna"]
