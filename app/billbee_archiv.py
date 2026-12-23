"""Billbee-Archiv und Übernahme: alle Bestellungen (+ Rechnungs-PDFs) und Artikel aus Billbee ins ERP holen,
bevor Billbee gekündigt wird. Bestehende Archiv-Einträge werden nie überschrieben (nur ergänzt)."""
import base64
import hashlib
import os
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from .connectors.base import parse_dt
from .connectors.billbee import BillbeeApi, _addr
from .lager import set_stock
from .models import BillbeeArchive, Product

ARCHIV = Path(os.environ.get("DATA_DIR", "./data")) / "archiv" / "billbee"


def _inv_no(o: dict) -> str:
    n = o.get("InvoiceNumber")
    return f"{o.get('InvoiceNumberPrefix') or ''}{n}{o.get('InvoiceNumberPostfix') or ''}" if n else ""


def archive_orders(api: BillbeeApi, s, company_id: int, von: str, bis: str = "", log=print) -> dict:
    """Alle Bestellungen ab `von` (JJJJ-MM-TT) als Rohdaten ins Archiv. Gibt Zähler zurück."""
    params = {"minOrderDate": f"{von}T00:00:00"}
    if bis:
        params["maxOrderDate"] = f"{bis}T23:59:59"
    neu = vorhanden = 0
    for o in api.pages("/orders", params, progress=lambda p, t: log(f"  Seite {p}/{t}") if p % 10 == 0 or p == t else None):
        bid = str(o.get("BillBeeOrderId") or o.get("Id"))
        row = s.get(BillbeeArchive, bid)
        if row:
            vorhanden += 1
            if not row.invoice_number and _inv_no(o):  # Rechnung kam später dazu
                row.invoice_number = _inv_no(o)
                row.invoice_date = parse_dt(o["InvoiceDate"]) if o.get("InvoiceDate") else None
                row.raw = o
            continue
        seller = o.get("Seller") or {}
        a = _addr(o.get("InvoiceAddress") or o.get("ShippingAddress") or {})
        s.add(BillbeeArchive(
            billbee_id=bid, company_id=company_id, order_number=str(o.get("OrderNumber") or ""),
            order_date=parse_dt(o["CreatedAt"]) if o.get("CreatedAt") else None,
            platform=(seller.get("Platform") or "")[:50], shop=(seller.get("BillbeeShopName") or "")[:100],
            customer=" ".join(x for x in [a["ship_name"], a["ship_company"]] if x)[:200],
            total=float(o.get("TotalCost") or 0), currency=o.get("Currency") or "EUR", state=int(o.get("State") or 0),
            invoice_number=_inv_no(o), invoice_date=parse_dt(o["InvoiceDate"]) if o.get("InvoiceDate") else None, raw=o))
        neu += 1
        if neu % 500 == 0:
            s.commit()
            log(f"  {neu} neu archiviert …")
    s.commit()
    return {"neu": neu, "vorhanden": vorhanden}


def fetch_invoice_pdf(api: BillbeeApi, row: BillbeeArchive) -> tuple[bytes, str]:
    """Rechnungs-PDF einer Bestellung, die in Billbee BEREITS eine Rechnung hat."""
    j = api.call("POST", f"/orders/CreateInvoice/{row.billbee_id}", params={"includeInvoicePdf": "true"})
    d = j.get("Data") or {}
    pdf = base64.b64decode(d.get("PDFData") or "") if d.get("PDFData") else b""
    nr = str(d.get("InvoiceNumber") or "")
    return pdf, nr


def archive_pdfs(api: BillbeeApi, s, company_id: int, limit: int = 0, test: bool = False, log=print) -> dict:
    """Rechnungs-PDFs für archivierte Bestellungen mit Rechnungsnummer holen.
    Sicherung: Liefert Billbee eine ANDERE Rechnungsnummer zurück, wird sofort abgebrochen."""
    # neueste zuerst: aktuelle Rechnungen sind sicher abrufbar, sehr alte evtl. nicht mehr
    rows = s.scalars(select(BillbeeArchive).where(BillbeeArchive.company_id == company_id,
                                                  BillbeeArchive.invoice_number != "", BillbeeArchive.pdf_path == "")
                     .order_by(BillbeeArchive.order_date.desc())).all()
    if test or limit:
        rows = rows[:3 if test else limit]
    ok = fehler = 0
    for row in rows:
        try:
            pdf, nr = fetch_invoice_pdf(api, row)
        except Exception as e:  # noqa: BLE001
            fehler += 1
            log(f"  {row.order_number} (Rechnung {row.invoice_number}, {row.order_date:%d.%m.%Y}): {e}")
            if fehler >= 20 and ok == 0:
                log("  Zu viele Fehler – abgebrochen.")
                break
            continue
        digits = lambda x: "".join(ch for ch in x if ch.isdigit())  # noqa: E731
        if nr and digits(nr) != digits(row.invoice_number):
            raise RuntimeError(f"ABBRUCH: Billbee meldet für {row.order_number} Rechnung {nr} statt {row.invoice_number}. "
                               "Es könnte eine neue Rechnung entstanden sein – bitte in Billbee prüfen!")
        if not pdf[:4] == b"%PDF":
            fehler += 1
            log(f"  {row.order_number}: keine PDF erhalten")
            continue
        year = (row.invoice_date or row.order_date or datetime.utcnow()).year
        path = ARCHIV / str(year) / f"{row.invoice_number.replace('/', '-')}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(pdf)
            os.chmod(path, 0o444)  # schreibgeschützt
        row.pdf_path, row.pdf_sha256 = str(path), hashlib.sha256(pdf).hexdigest()
        ok += 1
        if test:
            log(f"  OK: {row.order_number} → Rechnung {row.invoice_number} ({row.order_date:%d.%m.%Y}) gespeichert")
        if ok % 100 == 0:
            s.commit()
            log(f"  {ok} PDFs gespeichert …")
    s.commit()
    return {"pdfs": ok, "fehler": fehler, "offen": len(rows) - ok - fehler}


def import_products(api: BillbeeApi, s, company_id: int, take_stock: bool = False, log=print) -> dict:
    """Artikel aus Billbee: fehlende Artikel anlegen; bei vorhandenen nur leere Felder (EAN, Gewicht, Name)
    ergänzen. Preise werden NICHT übernommen (im ERP gepflegt). Bestand nur mit take_stock."""
    neu = ergaenzt = 0
    for p in api.pages("/products", {}, progress=lambda a, t: log(f"  Seite {a}/{t}") if a % 10 == 0 or a == t else None):
        sku = (p.get("SKU") or "").strip()
        if not sku:
            continue
        title = next((t.get("Text") for t in (p.get("Title") or []) if t.get("Text")), "") \
            if isinstance(p.get("Title"), list) else (p.get("Title") or "")
        row = s.scalar(select(Product).where(Product.company_id == company_id, Product.sku == sku))
        if not row:
            row = Product(company_id=company_id, sku=sku, name=title[:500], stock=0)
            s.add(row)
            neu += 1
        else:
            ergaenzt += 1
        if not row.name and title:
            row.name = title[:500]
        if not row.ean and p.get("EAN"):
            row.ean = str(p["EAN"])[:20]
        w = p.get("Weight") or p.get("WeightNet")
        if not row.weight_g and w:
            row.weight_g = int(float(w))  # Billbee: Gramm
        if take_stock and p.get("StockCurrent") is not None:
            set_stock(s, row, max(int(float(p["StockCurrent"])), 0), "Import Billbee")
    s.commit()
    return {"neu": neu, "vorhanden": ergaenzt}
