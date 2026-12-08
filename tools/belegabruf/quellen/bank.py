"""Kontoumsätze per FinTS/HBCI (z. B. Volksbanken über Atruvia). Nur lesend – das Skript kann nichts überweisen.

- PIN liegt im macOS-Schlüsselbund (Dienst "Buchhaltung-Abruf-Bank", Konto = Anmeldename), nie in config.yaml.
  Einrichten mit bank-einrichten.command. Auf einem Server: Umgebungsvariable BELEGABRUF_PIN_<NAME>
  (oder eigener Name per "pin_env"), z. B. über die .env von Docker.
- Freigaben (SCA, etwa alle 90 Tage) über eine App mit „Decoupled“-Verfahren, z. B. SecureGo plus:
  das Skript zeigt eine Mitteilung und wartet bis zu 5 Minuten auf die Bestätigung in der App.
- Braucht eine FinTS-Produkt-ID (kostenlose Registrierung bei der Deutschen Kreditwirtschaft).
"""
import base64
import os
import re
import shutil
import subprocess
import time
from datetime import timedelta
from pathlib import Path

from .common import Monat, log, schreibe_csv

ATRUVIA = "https://fints1.atruvia.de/cgi-bin/hbciservlet"
DIENST = "Buchhaltung-Abruf-Bank"
ORDNER = Path(os.environ.get("BELEGABRUF_ZUSTAND_DIR") or Path(__file__).resolve().parent.parent)

SPALTEN = [  # (Spaltenname, Schlüssel im FinTS-Datensatz)
    ("Buchungstag", "date"), ("Valuta", "entry_date"), ("Betrag", "amount"), ("Waehrung", "currency"),
    ("Name", "applicant_name"), ("IBAN", "applicant_iban"), ("BIC", "applicant_bin"),
    ("Verwendungszweck", "purpose"), ("Buchungstext", "posting_text"), ("Primanota", "prima_nota"),
    ("End-to-End-Referenz", "end_to_end_reference"), ("Mandatsreferenz", "additional_position_reference"),
    ("Glaeubiger-ID", "applicant_creditor_id"), ("Kundenreferenz", "customer_reference"),
    ("Status", "status"), ("GV-Code", "id"),
]


def _pin_variable(konto: dict) -> str:
    return konto.get("pin_env") or "BELEGABRUF_PIN_" + re.sub(r"[^A-Z0-9]", "_", str(konto["name"]).upper())


def _pin(konto: dict) -> str:
    """PIN aus dem macOS-Schlüsselbund, sonst (Server/Docker) aus einer Umgebungsvariablen."""
    if shutil.which("security"):
        r = subprocess.run(["security", "find-generic-password", "-s", DIENST, "-a", konto["benutzer"], "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.strip()
    pin = os.environ.get(_pin_variable(konto))
    if pin:
        return pin
    raise RuntimeError(f"Bank-PIN fehlt – Mac: bank-einrichten.command ausführen; "
                       f"Server: Umgebungsvariable {_pin_variable(konto)} setzen")


def _mitteilung(text: str):
    try:
        subprocess.run(["osascript", "-e", f'display notification "{text}" with title "Buchhaltungs-Abruf" sound name "Glass"'],
                       timeout=10)
    except Exception:
        pass


def _zustand_datei(konto: dict) -> Path:
    ORDNER.mkdir(parents=True, exist_ok=True)
    return ORDNER / f".bank_{re.sub(r'[^A-Za-z0-9_-]', '_', str(konto['name']))}.zustand"


def _client(konto: dict, interaktiv: bool = False):
    from fints.client import FinTS3PinTanClient
    datei = _zustand_datei(konto)
    daten = base64.b64decode(datei.read_bytes()) if datei.exists() else None
    client = FinTS3PinTanClient(str(konto["blz"]), konto["benutzer"], _pin(konto),
                                konto.get("server", ATRUVIA), product_id=konto["produkt_id"], from_data=daten)
    if interaktiv:
        from fints.utils import minimal_interactive_cli_bootstrap
        minimal_interactive_cli_bootstrap(client)
    else:
        if not client.get_current_tan_mechanism():
            client.fetch_tan_mechanisms()
            verfahren = client.get_tan_mechanisms()
            wunsch = (konto.get("tan_verfahren") or "SecureGo").lower()
            wahl = next((k for k, v in verfahren.items() if wunsch in str(v.name).lower()), None)
            if wahl is None:
                raise RuntimeError("TAN-Verfahren nicht gefunden – bitte bank-einrichten.command ausführen")
            client.set_tan_mechanism(wahl)
        if client.selected_tan_medium is None and client.is_tan_media_required():
            raise RuntimeError("TAN-Medium nicht gewählt – bitte bank-einrichten.command ausführen")
    return client


def _freigabe(client, antwort, interaktiv=False, wartezeit=300):
    from fints.client import NeedTANResponse
    while isinstance(antwort, NeedTANResponse):
        if not antwort.decoupled:
            if not interaktiv:
                raise RuntimeError("Bank verlangt eine TAN-Eingabe – bitte bank-einrichten.command ausführen")
            antwort = client.send_tan(antwort, input("TAN: ").strip())
            continue
        hinweis = "Bitte den Bankzugriff in SecureGo plus bestätigen (Buchhaltungs-Abruf)."
        log.info("  %s", hinweis)
        _mitteilung(hinweis)
        if interaktiv:
            print("\n>>> " + hinweis + " Danach hier Enter drücken.")
            input()
        ende = time.time() + wartezeit
        while True:
            antwort = client.send_tan(antwort, "")
            if not isinstance(antwort, NeedTANResponse) or not antwort.decoupled or time.time() > ende:
                break
            time.sleep(5)
        if isinstance(antwort, NeedTANResponse) and antwort.decoupled:
            raise RuntimeError("Freigabe in SecureGo plus nicht innerhalb von 5 Minuten erteilt – später erneut starten")
    return antwort


def _konten(client, konto, interaktiv=False):
    konten = _freigabe(client, client.get_sepa_accounts(), interaktiv)
    filter_ = [str(x).replace(" ", "")[-4:] for x in (konto.get("konten") or [])]
    if filter_:
        konten = [k for k in konten if k.iban[-4:] in filter_]
    return konten


def _speichern(client, konto):
    datei = _zustand_datei(konto)
    datei.write_bytes(base64.b64encode(client.deconstruct(including_private=True)))
    datei.chmod(0o600)


def _zeile(t) -> dict:
    d = dict(t.data)
    z = {}
    for name, key in SPALTEN:
        v = d.pop(key, "")
        if key == "amount" and hasattr(v, "amount"):
            z["Waehrung"] = getattr(v, "currency", "") or d.get("currency", "")
            v = str(v.amount)
        z.setdefault(name, "" if v is None else str(v))
    for k, v in d.items():  # alles Übrige unverändert anhängen
        z[k] = "" if v is None else str(v)
    return z


def test(konto: dict) -> str:
    client = _client(konto)
    with client:
        if client.init_tan_response:
            _freigabe(client, client.init_tan_response)
        konten = _konten(client, konto)
    _speichern(client, konto)
    return f"Anmeldung ok, {len(konten)} Konto/Konten (…{', …'.join(k.iban[-4:] for k in konten)})"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    client = _client(konto)
    erg = []
    with client:
        if client.init_tan_response:
            _freigabe(client, client.init_tan_response)
        for k in _konten(client, konto):
            umsaetze = _freigabe(client, client.get_transactions(k, monat.start.date(), (monat.ende - timedelta(days=1)).date()))
            zeilen = [_zeile(t) for t in umsaetze]
            n = schreibe_csv(ziel / f"Umsaetze_{k.iban[-4:]}_{monat.label}.csv", zeilen, [s for s, _ in SPALTEN])
            erg.append(f"…{k.iban[-4:]}: {n} Umsätze")
    _speichern(client, konto)
    return erg


def einrichten(konto: dict):
    """Interaktive Ersteinrichtung im Terminal: TAN-Verfahren wählen, Freigabe, Konten anzeigen."""
    client = _client(konto, interaktiv=True)
    with client:
        if client.init_tan_response:
            _freigabe(client, client.init_tan_response, interaktiv=True)
        konten = _konten(client, konto, interaktiv=True)
    _speichern(client, konto)
    print(f"\nEingerichtet: {konto['name']} – {len(konten)} Konto/Konten:")
    for k in konten:
        print(f"   …{k.iban[-4:]}")
