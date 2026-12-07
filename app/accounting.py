"""Buchhaltung: Monatspaket je Firma für das Steuerbüro.

Inhalt der ZIP-Datei:
- DATEV-Buchungsstapel (EXTF, Version 700, Formatversion 13) aller Rechnungen und Korrekturen
- Rechnungsausgangsbuch.csv (jede Rechnung mit Netto/Steuer/Brutto, Land, Kanal)
- OSS-Übersicht.csv (Summen je Land und Steuersatz)
- alle Rechnungs-PDFs des Monats (mit eingebetteter E-Rechnung)

Die Kontenzuordnung steht pro Firma in config.yaml unter `datev:` und sollte einmal mit dem
Steuerbüro abgestimmt werden.
"""
import csv
import io
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from .config import Config
from .models import Company, Invoice, Order

# Standard-Konten (bitte mit dem Steuerbüro abstimmen)
DEFAULTS = {
    "03": {"inland": "8400", "eu_oss": "8320", "ausfuhr": "8120", "debitor": "10000"},
    "04": {"inland": "4400", "eu_oss": "4320", "ausfuhr": "4120", "debitor": "10000"},
}
DATEV_COLUMNS = ["Umsatz (ohne Soll/Haben-Kz)", "Soll/Haben-Kennzeichen", "WKZ Umsatz", "Kurs",
                 "Basis-Umsatz", "WKZ Basis-Umsatz", "Konto", "Gegenkonto (ohne BU-Schlüssel)",
                 "BU-Schlüssel", "Belegdatum", "Belegfeld 1", "Belegfeld 2", "Skonto", "Buchungstext"]


class AccountingError(Exception):
    pass


def _de(x) -> str:
    return f"{Decimal(str(x)):.2f}".replace(".", ",")


def _q(s: str) -> str:
    return '"' + str(s).replace('"', "'") + '"'


def month_range(month: str) -> tuple[datetime, datetime]:
    y, m = map(int, month.split("-"))
    return datetime(y, m, 1), datetime(y + (m == 12), m % 12 + 1, 1)


def _accounts(cfg: Config, company_key: str) -> dict:
    cc = next(c for c in cfg.companies if c.key == company_key)
    d = getattr(cc, "datev", None) or {}
    skr = str(d.get("skr", "03")).zfill(2)
    acc = {**DEFAULTS.get(skr, DEFAULTS["03"]), **{k: str(v) for k, v in (d.get("konten") or {}).items()}}
    return {"skr": skr, "berater": str(d.get("berater", "")), "mandant": str(d.get("mandant", "")),
            "wj_beginn": str(d.get("wj_beginn", "0101")), "laenge": int(d.get("sachkontenlaenge", 4)),
            "konten": acc, "debitoren": {k: str(v) for k, v in (d.get("debitoren") or {}).items()},
            "oss_konten": {k.upper(): str(v) for k, v in (d.get("oss_konten") or {}).items()}}


def _revenue_account(a: dict, inv: Invoice) -> str:
    country = (inv.customer.get("country") or "DE").upper()
    rate = Decimal(inv.taxes[0]["rate"]) if inv.taxes else Decimal("19")
    if country == "DE":
        return a["konten"]["inland"]
    if rate == 0:
        return a["konten"]["ausfuhr"]
    return a["oss_konten"].get(country, a["konten"]["eu_oss"])


def load_invoices(s, company: Company, month: str) -> list[tuple[Invoice, Order | None]]:
    start, end = month_range(month)
    invs = s.scalars(select(Invoice).where(Invoice.company_id == company.id,
                                           Invoice.invoice_date >= start, Invoice.invoice_date < end)
                     .order_by(Invoice.number)).all()
    orders = {o.id: o for o in s.scalars(select(Order).where(
        Order.id.in_([i.order_id for i in invs if i.order_id]))).all()}
    return [(i, orders.get(i.order_id)) for i in invs]


def datev_csv(cfg: Config, company: Company, month: str, rows) -> bytes:
    a = _accounts(cfg, company.key)
    start, end = month_range(month)
    last_day = end - timedelta(days=1)
    wj = f"{start.year}{a['wj_beginn']}"
    header = ["EXTF", "700", "21", _q("Buchungsstapel"), "13", datetime.now().strftime("%Y%m%d%H%M%S%f")[:17],
              "", _q("RE"), _q("Haendler-ERP"), "", a["berater"], a["mandant"], wj, str(a["laenge"]),
              start.strftime("%Y%m%d"), last_day.strftime("%Y%m%d"), _q(f"Ausgangsrechnungen {month}"),
              "", "1", "0", "0", _q("EUR"), "", "", "", "", _q(a["skr"]), "", "", "", ""]
    out = io.StringIO()
    out.write(";".join(header) + "\r\n")
    out.write(";".join(DATEV_COLUMNS) + "\r\n")
    for inv, order in rows:
        account_key = order.account_key if order else ""
        debitor = a["debitoren"].get(account_key, a["konten"]["debitor"])
        sh = "H" if inv.kind == "korrektur" else "S"
        text = f"{'Korrektur ' if inv.kind == 'korrektur' else ''}{inv.customer.get('name', '')}"[:60]
        line = [_de(inv.gross), _q(sh), _q(inv.currency), "", "", "", debitor, _revenue_account(a, inv), "",
                inv.invoice_date.strftime("%d%m"), _q(inv.number[:36]),
                _q((order.external_id if order else "")[:36]), "", _q(text)]
        out.write(";".join(line) + "\r\n")
    return out.getvalue().encode("cp1252", errors="replace")


def invoice_book_csv(cfg: Config, rows) -> bytes:
    names = {a.key: a.name for a in cfg.accounts}
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Rechnungsnummer", "Art", "Rechnungsdatum", "Leistungsdatum", "Kunde", "Land", "Kanal",
                "Bestellnummer", "Steuersatz", "Netto", "Steuer", "Brutto", "Waehrung", "Korrigiert",
                "SHA256"])
    numbers = {i.id: i.number for i, _ in rows}
    for inv, order in rows:
        sign = -1 if inv.kind == "korrektur" else 1
        w.writerow([inv.number, "Rechnungskorrektur" if inv.kind == "korrektur" else "Rechnung",
                    inv.invoice_date.strftime("%d.%m.%Y"), inv.service_date.strftime("%d.%m.%Y"),
                    inv.customer.get("name", ""), inv.customer.get("country", ""),
                    names.get(order.account_key, order.account_key) if order else "",
                    order.external_id if order else "",
                    inv.taxes[0]["rate"] if inv.taxes else "", _de(sign * Decimal(str(inv.net))),
                    _de(sign * Decimal(str(inv.tax))), _de(sign * Decimal(str(inv.gross))), inv.currency,
                    numbers.get(inv.corrects_id, "") if inv.corrects_id else "", inv.sha256])
    return ("﻿" + out.getvalue()).encode("utf-8")  # mit BOM, damit Excel Umlaute erkennt


def oss_summary(rows) -> list[dict]:
    sums = defaultdict(lambda: {"net": Decimal("0"), "tax": Decimal("0"), "gross": Decimal("0"), "n": 0})
    for inv, _ in rows:
        sign = -1 if inv.kind == "korrektur" else 1
        key = ((inv.customer.get("country") or "DE").upper(), inv.taxes[0]["rate"] if inv.taxes else "")
        sums[key]["net"] += sign * Decimal(str(inv.net))
        sums[key]["tax"] += sign * Decimal(str(inv.tax))
        sums[key]["gross"] += sign * Decimal(str(inv.gross))
        sums[key]["n"] += 1
    return [{"country": k[0], "rate": k[1], **v} for k, v in sorted(sums.items())]


def oss_csv(rows) -> bytes:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(["Land", "Steuersatz", "Anzahl", "Netto", "Steuer", "Brutto", "Art"])
    for r in oss_summary(rows):
        art = "Inland" if r["country"] == "DE" else ("Ausfuhr (steuerfrei)" if Decimal(r["rate"] or 0) == 0 else "EU-OSS")
        w.writerow([r["country"], r["rate"], r["n"], _de(r["net"]), _de(r["tax"]), _de(r["gross"]), art])
    return ("﻿" + out.getvalue()).encode("utf-8")


def month_package(cfg: Config, s, company_key: str, month: str) -> tuple[str, bytes]:
    company = s.scalar(select(Company).where(Company.key == company_key))
    if not company:
        raise AccountingError("Firma unbekannt")
    rows = load_invoices(s, company, month)
    if not rows:
        raise AccountingError(f"Keine Rechnungen für {company.name} im {month}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"EXTF_Buchungsstapel_{company.key}_{month}.csv", datev_csv(cfg, company, month, rows))
        z.writestr(f"Rechnungsausgangsbuch_{company.key}_{month}.csv", invoice_book_csv(cfg, rows))
        z.writestr(f"OSS-Uebersicht_{company.key}_{month}.csv", oss_csv(rows))
        missing = []
        for inv, _ in rows:
            p = Path(inv.pdf_path)
            if p.exists():
                z.write(p, f"Rechnungen/{p.name}")
            else:
                missing.append(inv.number)
        z.writestr("LIESMICH.txt", (
            f"Monatspaket {company.name} {month}\r\n"
            f"Erstellt: {datetime.now():%d.%m.%Y %H:%M}\r\n"
            f"Rechnungen und Korrekturen: {len(rows)}\r\n"
            "EXTF_Buchungsstapel: DATEV-Import (Buchungsstapel). Kontenzuordnung siehe config.yaml (datev).\r\n"
            "Rechnungsausgangsbuch: Liste aller Ausgangsrechnungen inkl. Prüfsumme (SHA-256) der PDFs.\r\n"
            "OSS-Uebersicht: Summen je Lieferland und Steuersatz.\r\n"
            + (f"FEHLENDE PDFs: {', '.join(missing)}\r\n" if missing else "")).encode("cp1252", errors="replace"))
    return f"Buchhaltung_{company.key}_{month}.zip", buf.getvalue()
