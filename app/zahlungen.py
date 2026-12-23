"""Zahlungseingänge aus dem Kontoauszug (CAMT.053) und Stornieren mit Erstattung und Beleg."""
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select

from . import invoicing
from .models import Invoice, Order
from .payments import get_provider


class ZahlungError(Exception):
    pass


def parse_camt(data: bytes) -> list[dict]:
    """Gutschriften aus CAMT.053/052 (XML oder ZIP mit XML-Dateien)."""
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 50_000_000:
                raise ZahlungError("Datei zu groß")
            return [e for n in z.namelist() if n.lower().endswith(".xml") for e in parse_camt(z.read(n))]
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ZahlungError("Datei abgelehnt (unerlaubter Inhalt)")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ZahlungError("Keine lesbare CAMT-Datei")
    for el in root.iter():
        el.tag = el.tag.split("}")[-1]
    out = []
    for n in root.iter("Ntry"):
        if n.findtext("CdtDbtInd") != "CRDT" or n.findtext("RvslInd") == "true":
            continue
        status = n.findtext("Sts/Cd") or n.findtext("Sts") or "BOOK"
        if status.strip() != "BOOK":
            continue
        details = n.findall("NtryDtls/TxDtls")
        for t in details or [n]:  # Sammelbuchung: jede Einzelzahlung für sich
            amt = t.find("AmtDtls/TxAmt/Amt") if t.find("AmtDtls/TxAmt/Amt") is not None else t.find("Amt")
            if amt is None and len(details) <= 1:
                amt = n.find("Amt")
            if amt is None:
                continue
            out.append({"amount": Decimal(amt.text), "currency": amt.get("Ccy", "EUR"),
                        "text": " ".join(u.text or "" for u in t.iter("Ustrd")),
                        "name": next((x.text for x in t.iter("Nm") if x.text), ""),
                        "date": n.findtext("BookgDt/Dt") or ""})
    return out


def match(s, entries: list[dict]) -> tuple[list[tuple[dict, int]], list[dict]]:
    """Zuordnung nur, wenn Bestellnummer im Verwendungszweck UND Betrag genau passen."""
    open_orders = s.scalars(select(Order).where(Order.status == "zahlung_offen")).all()
    hits, rest, used = [], [], set()
    for e in entries:
        found = [o for o in open_orders if o.id not in used and e["currency"] == o.currency
                 and Decimal(str(o.total)).quantize(Decimal("0.01")) == e["amount"]
                 and re.search(rf"(?<![A-Za-z0-9]){re.escape(o.external_id.lstrip('#'))}(?![0-9])", e["text"], re.I)]
        if len(found) == 1:
            used.add(found[0].id)
            hits.append((e, found[0].id))
        else:
            rest.append(e)
    return hits, rest


def cancel_order(cfg, s, order_id: int) -> str:
    """Eigene Shop-Bestellung vor dem Versand stornieren: erstatten, dann Rechnungskorrektur."""
    o = s.get(Order, order_id)
    if o.channel != "shop":
        raise ZahlungError("Marktplatz-Bestellungen bitte beim Marktplatz stornieren und erstatten – "
                           "er verwaltet das Geld")
    if o.status not in ("neu", "zahlung_offen", "zurueckgestellt", "storniert"):
        raise ZahlungError("Erst das Label stornieren; nach dem Versand über „Retoure“ erstatten")
    raw, msgs = dict(o.raw or {}), []
    paid = o.status != "zahlung_offen" and str(o.channel_status).startswith("bezahlt")
    if paid and not raw.get("erstattung"):
        shop = next((x for x in cfg.shops if x.key == o.account_key), None)
        if o.payment_method in ("paypal", "stripe"):
            ref = get_provider(o.payment_method, shop.payments[o.payment_method]).refund(o)
            msgs.append(f"{o.total:.2f} {o.currency} über {o.payment_method} erstattet")
        else:
            ref = "manuell"
            msgs.append(f"Bitte {o.total:.2f} {o.currency} an den Kunden zurücküberweisen")
        raw["erstattung"] = {"referenz": ref, "betrag": f"{o.total:.2f}", "datum": datetime.utcnow().isoformat()}
        o.raw = raw
    o.status = "storniert"
    s.commit()  # Erstattung sofort festhalten, auch wenn der Beleg danach scheitert
    for inv in s.scalars(select(Invoice).where(Invoice.order_id == o.id, Invoice.kind == "rechnung")).all():
        if not s.scalar(select(Invoice.id).where(Invoice.corrects_id == inv.id)):
            corr = invoicing.create_correction(cfg, s, inv.id)
            msgs.append(f"Rechnungskorrektur {corr.number} erstellt")
    return "Storniert. " + "; ".join(msgs)
