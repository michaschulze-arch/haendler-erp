"""Tests für tools/belegabruf (ohne Netzwerk)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "belegabruf"))
pytest.importorskip("requests")  # Belegabruf hat eigene requirements.txt

from quellen.common import Monat, flach  # noqa: E402


def test_monatsgrenzen_berlin():
    m = Monat(2026, 11)
    assert m.label == "2026-11"
    assert Monat.iso_z(m.start) == "2026-10-31T23:00:00Z"
    assert Monat.iso_z(m.letzte_sekunde) == "2026-11-30T22:59:59Z"
    dez = Monat(2026, 12)
    assert dez.ende.year == 2027 and dez.ende.month == 1


def test_flach_behaelt_text_und_fuehrende_nullen():
    z = flach({"a": {"b": "0123"}, "c": [1, 2], "d": None})
    assert z == {"a.b": "0123", "c": "[1, 2]", "d": ""}


def test_tricoma_pruefsumme_wie_php():
    pytest.importorskip("passlib")
    from quellen.tricoma import _pruefsumme
    # Referenzwerte aus PHP: md5(crypt($token, (string)$timestamp))
    assert _pruefsumme("abc123def4567890xyz", 1796650000) == "e905f61f2a58af98901fba433d7a711c"
