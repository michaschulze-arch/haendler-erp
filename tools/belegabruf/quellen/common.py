"""Gemeinsame Hilfsfunktionen: Monatsgrenzen, HTTP mit Wiederholung, Dateiausgabe."""
import csv
import json
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger("abruf")
UTC = ZoneInfo("UTC")


class Monat:
    """Ein Kalendermonat in der lokalen Zeitzone. `ende` ist exklusiv (1. des Folgemonats)."""

    def __init__(self, jahr: int, monat: int, tz: str = "Europe/Berlin"):
        self.tz = ZoneInfo(tz)
        self.jahr, self.monat = jahr, monat
        self.start = datetime(jahr, monat, 1, tzinfo=self.tz)
        ny, nm = (jahr + 1, 1) if monat == 12 else (jahr, monat + 1)
        self.ende = datetime(ny, nm, 1, tzinfo=self.tz)

    @property
    def label(self) -> str:
        return f"{self.jahr:04d}-{self.monat:02d}"

    @property
    def letzte_sekunde(self) -> datetime:
        return self.ende - timedelta(seconds=1)

    @staticmethod
    def iso_z(dt: datetime, ms: bool = False) -> str:
        u = dt.astimezone(UTC)
        if ms:
            return u.strftime("%Y-%m-%dT%H:%M:%S.") + f"{u.microsecond // 1000:03d}Z"
        return u.strftime("%Y-%m-%dT%H:%M:%SZ")

    def enthaelt(self, dt: datetime) -> bool:
        return self.start <= dt < self.ende


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class ApiFehler(RuntimeError):
    def __init__(self, status: int, text: str):
        super().__init__(f"HTTP {status}: {text[:600]}")
        self.status = status


def anfrage(methode: str, url: str, versuche: int = 6, **kw) -> requests.Response:
    """HTTP-Anfrage; wiederholt bei 429 (Ratenlimit) und 5xx mit wachsender Wartezeit."""
    kw.setdefault("timeout", 120)
    for i in range(versuche):
        try:
            r = requests.request(methode, url, **kw)
        except requests.ConnectionError as e:
            if i == versuche - 1:
                raise
            log.warning("Verbindungsfehler (%s), neuer Versuch …", e)
            time.sleep(2 ** i * 2)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            try:
                warte = float(r.headers.get("Retry-After", ""))
            except ValueError:
                warte = 0
            warte = warte or min(60, 2 ** i * 2)
            log.warning("HTTP %s von %s – warte %ss", r.status_code, url.split("?")[0], warte)
            time.sleep(warte)
            continue
        if not r.ok:
            raise ApiFehler(r.status_code, r.text)
        return r
    raise ApiFehler(r.status_code, r.text)


def flach(d: dict, prefix: str = "") -> dict:
    """Verschachtelte Felder zu 'a.b.c'-Spalten; Listen als JSON-Text. Alles als Text (führende Nullen bleiben)."""
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flach(v, key + "."))
        elif isinstance(v, list):
            out[key] = json.dumps(v, ensure_ascii=False)
        elif v is None:
            out[key] = ""
        else:
            out[key] = str(v)
    return out


def _atomar(pfad: Path):
    pfad.parent.mkdir(parents=True, exist_ok=True)
    return pfad.with_name(pfad.name + ".tmp")


def schreibe_csv(pfad: Path, zeilen: list, spalten: list | None = None) -> int:
    zeilen = [flach(z) for z in zeilen]
    felder = list(spalten or [])
    for z in zeilen:
        for k in z:
            if k not in felder:
                felder.append(k)
    tmp = _atomar(pfad)
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=felder or ["(keine Daten)"], delimiter=";")
        w.writeheader()
        w.writerows(zeilen)
    os.replace(tmp, pfad)
    return len(zeilen)


def schreibe_json(pfad: Path, daten) -> None:
    tmp = _atomar(pfad)
    tmp.write_text(json.dumps(daten, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, pfad)


def schreibe_bytes(pfad: Path, inhalt: bytes) -> None:
    tmp = _atomar(pfad)
    tmp.write_bytes(inhalt)
    os.replace(tmp, pfad)
