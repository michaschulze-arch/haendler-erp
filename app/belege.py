"""Belegabruf im ERP: holt Abrechnungen, Belege und Umsätze der Kanäle (tools/belegabruf) je Firma und Monat.

Konfiguration je Firma in config.yaml unter `belegabruf:` – dasselbe Format wie im eigenständigen Werkzeug
(paypal, stripe, amazon, shopify, shopware5, ebay, otto, billbee, tricoma, bank …).
Ablage: DATA_DIR/belege/<Firma>/<JJJJ-MM>/<Kanal_Konto>/ und _Status.txt.
Alle Zugriffe sind nur lesend.
"""
import io
import logging
import os
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import CompanyConfig, Config
from .shipping.service import DATA_DIR

TOOL_DIR = Path(os.environ.get("BELEGABRUF_DIR") or Path(__file__).resolve().parent.parent / "tools" / "belegabruf")
BELEG_DIR = DATA_DIR / "belege"
BERLIN = ZoneInfo("Europe/Berlin")
os.environ.setdefault("BELEGABRUF_ZUSTAND_DIR", str(DATA_DIR / "belege" / ".zustand"))

log = logging.getLogger(__name__)
_lock = threading.Lock()
laufend: dict = {}          # firma_key -> Beschreibung des laufenden Abrufs
letzte_meldung: dict = {}   # firma_key -> letzte Rückmeldung (Text)


class BelegFehler(Exception):
    pass


def _werkzeug():
    """Lädt tools/belegabruf erst bei Bedarf (eigene Abhängigkeiten: requests, passlib, fints)."""
    if not (TOOL_DIR / "abruf.py").exists():
        raise BelegFehler(f"Belegabruf nicht gefunden ({TOOL_DIR})")
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    try:
        import abruf  # noqa: WPS433
        from quellen.common import Monat
    except ImportError as e:
        raise BelegFehler(f"Belegabruf: Paket fehlt ({e.name}) – pip install -r tools/belegabruf/requirements.txt") from e
    return abruf, Monat


def vormonat() -> str:
    now = datetime.now(BERLIN)
    y, m = (now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)
    return f"{y}-{m:02d}"


def firma_dict(cc: CompanyConfig) -> dict:
    return {"name": cc.name, **(cc.belegabruf or {})}


def konten(cc: CompanyConfig) -> list[dict]:
    """Konfigurierte Konten einer Firma für die Anzeige (ohne Zugangsdaten)."""
    if not cc.belegabruf:
        return []
    try:
        abruf, _ = _werkzeug()
    except BelegFehler:
        return []
    return [{"ordner": name, "kanal": abschnitt, "aktiv": konto.get("aktiv", True) is not False}
            for abschnitt, _m, name, konto in abruf.konten(firma_dict(cc))]


def ordner(cc: CompanyConfig, monat: str) -> Path:
    return BELEG_DIR / cc.name / monat


def status(cc: CompanyConfig, monat: str) -> dict:
    """Liest _Status.txt: abgerufene Konten und offene Punkte der Checkliste."""
    f = ordner(cc, monat) / "_Status.txt"
    if not f.exists():
        return {"vorhanden": False, "zeit": "", "konten": [], "manuell": []}
    zeilen = f.read_text(encoding="utf-8").splitlines()
    zeit = next((z.split(":", 1)[1].strip() for z in zeilen if z.startswith("Abgerufen:")), "")
    kont, manuell = [], []
    for z in zeilen:
        if z.startswith("[ ] "):
            manuell.append(z[4:])
        elif z.startswith("[") and "] " in z:
            art, rest = z[1:].split("] ", 1)
            name, _, text = rest.partition(": ")
            kont.append({"art": art, "name": name, "text": text})
    return {"vorhanden": True, "zeit": zeit, "konten": kont, "manuell": manuell}


def dateien(cc: CompanyConfig, monat: str) -> list[dict]:
    basis = ordner(cc, monat)
    if not basis.exists():
        return []
    out = []
    for p in sorted(basis.rglob("*")):
        if p.is_file() and not p.name.startswith(".") and p.name != "_Status.txt" and not p.name.endswith(".tmp"):
            rel = p.relative_to(basis).as_posix()
            out.append({"pfad": rel, "ordner": rel.split("/", 1)[0] if "/" in rel else "", "name": p.name,
                        "groesse": p.stat().st_size})
    return out


def datei(cc: CompanyConfig, monat: str, pfad: str) -> Path:
    basis = ordner(cc, monat).resolve()
    p = (basis / pfad).resolve()
    if basis not in p.parents or not p.is_file():
        raise BelegFehler("Datei nicht gefunden")
    return p


def paket(cc: CompanyConfig, monat: str) -> tuple[str, bytes]:
    basis = ordner(cc, monat)
    if not basis.exists():
        raise BelegFehler(f"Für {monat} wurden noch keine Belege abgerufen")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(basis.rglob("*")):
            if p.is_file() and not p.name.startswith(".") and not p.name.endswith(".tmp"):
                z.write(p, p.relative_to(basis).as_posix())
    return f"Belege_{cc.key}_{monat}.zip", buf.getvalue()


def abrufen(cc: CompanyConfig, monat: str, test: bool = False, nur_konto: list | None = None) -> list[str]:
    """Abruf (oder Verbindungstest) für eine Firma und einen Monat. Blockiert; für die Oberfläche
    `im_hintergrund` verwenden."""
    if not cc.belegabruf:
        raise BelegFehler(f"Für {cc.name} ist kein Belegabruf eingerichtet (config.yaml → belegabruf)")
    abruf, Monat = _werkzeug()
    j, m = map(int, monat.split("-"))
    zeilen, fehler = abruf.firma_abrufen(firma_dict(cc), Monat(j, m), BELEG_DIR, nur_konto=nur_konto, test=test)
    return zeilen or ["(keine aktiven Konten)"]


def im_hintergrund(cc: CompanyConfig, monat: str, test: bool = False, nur_konto: list | None = None) -> bool:
    """Startet den Abruf in einem eigenen Thread. False, wenn für die Firma schon einer läuft."""
    with _lock:
        if cc.key in laufend:
            return False
        laufend[cc.key] = f"{'Verbindungstest' if test else 'Abruf'} {monat}"

    def lauf():
        try:
            zeilen = abrufen(cc, monat, test=test, nur_konto=nur_konto)
            letzte_meldung[cc.key] = (f"{'Verbindungstest' if test else 'Abruf'} {monat} – "
                                      f"{datetime.now(BERLIN):%d.%m.%Y %H:%M}:\n" + "\n".join(zeilen))
        except Exception as e:  # Fehler auf der Seite anzeigen statt den Thread sterben zu lassen
            log.exception("Belegabruf %s", cc.key)
            letzte_meldung[cc.key] = f"Fehler: {e}"
        finally:
            with _lock:
                laufend.pop(cc.key, None)

    threading.Thread(target=lauf, daemon=True).start()
    return True


def monatlich(cfg: Config):
    """Für den Zeitplan: Vormonat für alle Firmen mit Belegabruf."""
    monat = vormonat()
    for cc in cfg.companies:
        if cc.belegabruf:
            try:
                abrufen(cc, monat)
            except Exception:
                log.exception("Monatlicher Belegabruf %s", cc.key)
