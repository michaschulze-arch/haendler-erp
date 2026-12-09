"""Einstellungen aus der Weboberfläche.

Alles, was in der Oberfläche eingetragen wird (Kanäle, DHL-Konten, Firmendaten, Zahlungsarten),
liegt verschlüsselt in der Datenbank und überlagert die Werte aus config.yaml. So braucht man
die Datei nur noch für die Grundeinrichtung (Web-Passwort, Firmen).

Schlüssel für die Verschlüsselung: aus `secret` in config.yaml abgeleitet – diesen Wert daher
nicht ändern, sonst sind gespeicherte Zugangsdaten nicht mehr lesbar.
"""
import base64
import copy
import hashlib
import json
import re
from dataclasses import fields as dc_fields

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from .config import AccountConfig, Config, DhlAccountConfig
from .models import Base

PLACEHOLDER = re.compile(r"BITTE|WIRD-VOM|xxxx", re.I)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    value: Mapped[str] = mapped_column(Text)  # verschlüsseltes JSON


def _fernet(cfg: Config) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"einstellungen:{cfg.secret}".encode()).digest()))


def get(cfg: Config, s, key: str, default=None):
    row = s.get(Setting, key)
    if not row:
        return default
    try:
        return json.loads(_fernet(cfg).decrypt(row.value.encode()).decode())
    except (InvalidToken, ValueError):
        return default


def put(cfg: Config, s, key: str, value) -> None:
    token = _fernet(cfg).encrypt(json.dumps(value, ensure_ascii=False).encode()).decode()
    row = s.get(Setting, key) or Setting(key=key, value="")
    row.value = token
    s.add(row)
    s.commit()


def delete(s, key: str) -> None:
    row = s.get(Setting, key)
    if row:
        s.delete(row)
        s.commit()


def all_items(cfg: Config, s, prefix: str) -> dict:
    rows = s.scalars(select(Setting).where(Setting.key.like(prefix + "%"))).all()
    return {r.key[len(prefix):]: get(cfg, s, r.key) for r in rows}


def clean(v):
    """Platzhalter aus der Beispielkonfiguration als leer behandeln."""
    if isinstance(v, str) and PLACEHOLDER.search(v):
        return ""
    return v


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base or {})
    for k, v in (over or {}).items():
        out[k] = _merge(out.get(k), v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def apply(cfg: Config, s) -> None:
    """Gespeicherte Einstellungen in die laufende Konfiguration übernehmen (wirkt sofort)."""
    for key, data in all_items(cfg, s, "firma:").items():
        c = next((x for x in cfg.companies if x.key == key), None)
        if c and data:
            c.address = data.get("address", c.address)
            c.email = data.get("email", c.email)
            c.invoice = _merge(c.invoice, data.get("invoice", {}))
            c.smtp = _merge(c.smtp, data.get("smtp", {}))
            c.datev = _merge(c.datev, data.get("datev", {}))
    for key, data in all_items(cfg, s, "shop:").items():
        sh = next((x for x in cfg.shops if x.key == key), None)
        if sh and data:
            for k in ("delivery_time", "packs", "google_verification", "color", "logo_url", "shipping"):
                if k in data:
                    setattr(sh, k, data[k])
    for key, data in all_items(cfg, s, "zahlung:").items():
        sh = next((x for x in cfg.shops if x.key == key), None)
        if sh and data is not None:
            sh.payments = data
    allowed_dhl = {f.name for f in dc_fields(DhlAccountConfig)}
    for key, data in all_items(cfg, s, "dhl:").items():
        if not data:
            continue
        acc = DhlAccountConfig(**{k: v for k, v in data.items() if k in allowed_dhl})
        cfg.dhl_accounts[:] = [d for d in cfg.dhl_accounts if d.key != key] + [acc]
    allowed_acc = {f.name for f in dc_fields(AccountConfig)}
    for key, data in all_items(cfg, s, "konto:").items():
        if not data:
            continue
        acc = AccountConfig(**{k: v for k, v in data.items() if k in allowed_acc})
        idx = next((i for i, a in enumerate(cfg.accounts) if a.key == key), None)
        if idx is None:
            cfg.accounts.append(acc)
        else:
            cfg.accounts[idx] = acc
