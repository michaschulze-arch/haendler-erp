"""Berechtigungen je Bereich: was nicht erlaubt ist, ist gesperrt."""
from app.rechte import LAGER, allowed


def test_bereiche():
    assert allowed("admin", [], "POST", "/einstellungen/benutzer")
    for path in ("/einstellungen/benutzer", "/protokoll", "/regeln/speichern", "/abruf", "/neues"):
        assert not allowed("lager", [a for a in LAGER], "POST", path)
    assert allowed("lager", LAGER, "POST", "/bestellung/5/label")
    assert not allowed("lager", LAGER, "POST", "/bestellung/5/erstatten")
    assert not allowed("lager", LAGER, "POST", "/retoure/5/erstatten")
    assert allowed("lager", LAGER, "GET", "/rechnung/7.pdf") and not allowed("lager", LAGER, "POST", "/rechnung/7/korrektur")
    assert allowed("lager", ["einkauf"], "GET", "/einkaufsplanung") and not allowed("lager", ["einkauf"], "GET", "/bestellungen")
