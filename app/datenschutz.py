"""Kundendaten finden, herausgeben (Art. 15 DSGVO) und löschen (Art. 17), ohne Belege anzutasten.

Rechnungen und das Billbee-Archiv bleiben wegen der gesetzlichen Aufbewahrungspflicht unverändert."""
import logging
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from .models import BillbeeArchive, Invoice, MailLog, Order, Return

log = logging.getLogger("datenschutz")

PERSONAL = ("buyer_name", "buyer_email", "ship_name", "ship_company", "ship_street", "ship_street2", "ship_zip",
            "ship_city", "ship_phone", "note")
KEEP_RAW = ("id", "erstattung", "billbee_id", "storefront")  # technische Kennungen ohne Personenbezug


class DatenschutzError(Exception):
    pass


def search(s, term: str) -> list[Order]:
    term = term.strip().lower()
    if len(term) < 3:
        raise DatenschutzError("Bitte mindestens 3 Zeichen eingeben")
    fields = (Order.buyer_name, Order.buyer_email, Order.ship_name, Order.ship_company, Order.external_id)
    return s.scalars(select(Order).options(selectinload(Order.items))
                     .where(or_(*(func.lower(f).contains(term, autoescape=True) for f in fields)))
                     .order_by(Order.order_date.desc()).limit(200)).all()


def export(s, orders: list[Order], term: str) -> dict:
    ids = [o.id for o in orders]
    return {
        "suchbegriff": term, "erstellt_utc": datetime.utcnow().isoformat(timespec="seconds"),
        "bestellungen": [{"bestellnummer": o.external_id, "kanal": o.channel, "datum": o.order_date.isoformat(),
                          "status": o.status, "summe": f"{o.total:.2f} {o.currency}",
                          **{f: getattr(o, f) for f in PERSONAL if f != "note"}, "land": o.ship_country,
                          "sendungsnummer": o.tracking_number,
                          "artikel": [{"artikel": i.title, "menge": i.quantity} for i in o.items]} for o in orders],
        "rechnungen": [{"nummer": i.number, "datum": i.invoice_date.isoformat(), "anschrift": i.customer}
                       for i in s.scalars(select(Invoice).where(Invoice.order_id.in_(ids)))],
        "mails": [{"an": m.to, "betreff": m.subject, "datum": m.sent_at.isoformat()}
                  for m in s.scalars(select(MailLog).where(MailLog.order_id.in_(ids)))],
        "billbee_archiv": [{"bestellnummer": a.order_number, "kunde": a.customer, "rechnung": a.invoice_number}
                           for a in s.scalars(select(BillbeeArchive).where(
                               func.lower(BillbeeArchive.customer).contains(term.strip().lower(), autoescape=True))
                               .limit(500))],
    }


def anonymise(s, o: Order) -> None:
    if o.status not in ("versendet", "storniert", "fba", "laden"):
        raise DatenschutzError(f"{o.external_id}: noch in Bearbeitung – erst abschließen")
    if s.scalar(select(Return.id).where(Return.order_id == o.id, Return.status.in_(("angemeldet", "eingegangen")))):
        raise DatenschutzError(f"{o.external_id}: offene Retoure – erst abschließen")
    for f in PERSONAL:
        setattr(o, f, "")
    if (o.raw or {}).get("retoure"):
        Path(o.raw["retoure"]["datei"]).unlink(missing_ok=True)
    o.raw = {k: v for k, v in (o.raw or {}).items() if k in KEEP_RAW}
    if o.label_path:
        Path(o.label_path).unlink(missing_ok=True)  # das Label trägt die Anschrift
        o.label_path = None
    for m in s.scalars(select(MailLog).where(MailLog.order_id == o.id)):
        m.to = ""
    for r in s.scalars(select(Return).where(Return.order_id == o.id)):
        r.note = ""
    o.anonymised_at = datetime.utcnow()


def run_automatic(cfg, s) -> int:
    """Nach der in config.yaml genannten Frist (Tage je Kanal, „alle“ als Vorgabe). Ohne Eintrag passiert nichts."""
    rules = cfg.delete_pii_days
    if not rules:
        return 0
    invoicing = {a.key for a in cfg.accounts if a.invoices}
    done = 0
    candidates = s.scalars(select(Order).where(Order.status.in_(("versendet", "storniert", "fba")),
                                               Order.anonymised_at.is_(None))).all()
    for o in candidates:
        days = int(rules.get(o.channel, rules.get("alle", 0)) or 0)
        if not days or (o.shipped_at or o.order_date) > datetime.utcnow() - timedelta(days=days):
            continue
        if o.status == "versendet" and o.account_key in invoicing and not o.invoice_id:
            continue  # ohne Rechnung fehlte sonst die Anschrift für den Beleg
        try:
            anonymise(s, o)
            done += 1
        except DatenschutzError:
            pass
    s.commit()
    if done:
        log.info("%s Bestellungen nach Ablauf der Frist anonymisiert", done)
    return done
