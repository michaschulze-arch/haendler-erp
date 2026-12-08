"""Tests für die Seite „Belege“ (app/belege.py) mit einer Test-Quelle statt echter Schnittstellen."""
import io
import zipfile

import pytest

pytest.importorskip("requests")

from app import belege  # noqa: E402
from app.config import CompanyConfig  # noqa: E402


@pytest.fixture
def umgebung(tmp_path, monkeypatch):
    monkeypatch.setattr(belege, "BELEG_DIR", tmp_path)
    abruf, _ = belege._werkzeug()

    class Testquelle:
        @staticmethod
        def test(konto):
            return "Anmeldung ok"

        @staticmethod
        def abrufen(konto, monat, ziel):
            ziel.mkdir(parents=True, exist_ok=True)
            (ziel / f"Test_{monat.label}.csv").write_text("a;b\n1;2\n", encoding="utf-8")
            if konto.get("kaputt"):
                raise RuntimeError("HTTP 401")
            return ["1 Datei"]

    monkeypatch.setitem(abruf.QUELLEN, "testquelle", (Testquelle, "Test"))
    cc = CompanyConfig(key="muster", name="Muster GmbH", belegabruf={
        "testquelle": [{"name": "A"}, {"name": "B", "kaputt": True}, {"name": "C", "aktiv": False}],
        "manuell": ["Bank: Kontoauszüge"],
    })
    return cc


def test_abruf_status_und_dateien(umgebung):
    cc = umgebung
    zeilen = belege.abrufen(cc, "2026-11")
    assert zeilen[0].startswith("[OK] Test_A") and zeilen[1].startswith("[FEHLER] Test_B")
    st = belege.status(cc, "2026-11")
    assert [k["art"] for k in st["konten"]] == ["OK", "FEHLER"]
    assert st["manuell"] == ["Bank: Kontoauszüge"]
    assert {d["pfad"] for d in belege.dateien(cc, "2026-11")} == {"Test_A/Test_2026-11.csv", "Test_B/Test_2026-11.csv"}
    assert [k["aktiv"] for k in belege.konten(cc)] == [True, True, False]


def test_teilabruf_behaelt_andere_konten(umgebung):
    cc = umgebung
    belege.abrufen(cc, "2026-11")
    belege.abrufen(cc, "2026-11", nur_konto=["test_a"])
    assert [k["name"] for k in belege.status(cc, "2026-11")["konten"]] == ["Test_B", "Test_A"]


def test_verbindungstest_schreibt_nichts(umgebung):
    cc = umgebung
    assert belege.abrufen(cc, "2026-10", test=True)[0] == "[OK] Test_A: Anmeldung ok"
    assert belege.dateien(cc, "2026-10") == []


def test_dateipfade_ausserhalb_werden_abgelehnt(umgebung):
    cc = umgebung
    belege.abrufen(cc, "2026-11")
    assert belege.datei(cc, "2026-11", "Test_A/Test_2026-11.csv").name == "Test_2026-11.csv"
    for boese in ("../../etc/passwd", "/etc/passwd", "Test_A/../../x"):
        with pytest.raises(belege.BelegFehler):
            belege.datei(cc, "2026-11", boese)


def test_zip_paket(umgebung):
    cc = umgebung
    belege.abrufen(cc, "2026-11")
    name, data = belege.paket(cc, "2026-11")
    assert name == "Belege_muster_2026-11.zip"
    assert "_Status.txt" in zipfile.ZipFile(io.BytesIO(data)).namelist()


def test_ohne_einrichtung_klare_meldung():
    with pytest.raises(belege.BelegFehler, match="kein Belegabruf"):
        belege.abrufen(CompanyConfig(key="x", name="X"), "2026-11")
