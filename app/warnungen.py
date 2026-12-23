"""E-Mail-Warnung, wenn ein Abruf, eine Versandmeldung oder die Sicherung ausfällt.

Je Störung höchstens eine Mail am Tag. Fällt der ganze Server aus, kann er nicht warnen – das
übernimmt scripts/abholen.sh auf der Reserve."""
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import func, select

from . import mailer
from . import settings as einst
from .models import Company, Order, SyncState

log = logging.getLogger("warnung")


def problems(cfg, s, data_dir) -> dict[str, dict[str, str]]:
    """{Firma: {Kennung: Meldung}}"""
    out: dict[str, dict[str, str]] = {}
    for acc in cfg.accounts:
        st = s.get(SyncState, acc.key) if acc.active else None
        if st and st.last_error:
            out.setdefault(acc.company, {})[f"abruf:{acc.key}"] = f"Abruf {acc.name} fehlgeschlagen: {st.last_error[:300]}"
    stuck = select(Company.key, func.count()).join(Order, Order.company_id == Company.id).where(
        Order.status == "label_erstellt", Order.last_error.is_not(None)).group_by(Company.key)
    for key, n in s.execute(stuck):
        out.setdefault(key, {})["versand"] = f"{n} Sendung(en) konnten nicht an den Marktplatz gemeldet werden."
    marker = data_dir / "letzte_sicherung"  # schreibt scripts/sicherung.sh
    if marker.exists() and time.time() - marker.stat().st_mtime > 3 * 3600:
        for c in cfg.companies:
            out.setdefault(c.key, {})["sicherung"] = "Seit über 3 Stunden gibt es keine neue Sicherung."
    return out


def check(cfg, s, data_dir, send=mailer.send) -> int:
    now = datetime.utcnow()
    sent_at = einst.get(cfg, s, "warnungen") or {}
    current = problems(cfg, s, data_dir)
    active = {f"{c}|{k}" for c, items in current.items() for k in items}
    sent_at = {k: v for k, v in sent_at.items() if k in active}  # behobene Störungen vergessen
    mails = 0
    for company_key, items in current.items():
        fresh = {k: m for k, m in items.items()
                 if datetime.fromisoformat(sent_at.get(f"{company_key}|{k}", "2000-01-01")) < now - timedelta(hours=24)}
        cc = next((c for c in cfg.companies if c.key == company_key), None)
        to = (cc.invoice.get("warn_email") or cc.email) if cc else ""
        if not fresh or not to:
            continue
        try:
            send(cfg, company_key, to, f"Warnung {cfg.app_name}: {len(fresh)} Störung(en)",
                 "\n".join(fresh.values()) + (f"\n\n{cfg.public_url}" if cfg.public_url else ""))
        except Exception as e:  # ohne Mail bleibt die Anzeige in der Oberfläche
            log.warning("Warnmail nicht gesendet: %s", e)
            continue
        mails += 1
        sent_at.update({f"{company_key}|{k}": now.isoformat() for k in fresh})
    einst.put(cfg, s, "warnungen", sent_at)
    return mails
