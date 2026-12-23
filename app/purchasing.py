"""Einkauf: Bestellvorschläge, Entwürfe, PDF, Versand an Lieferanten, Wareneingang.

Grundsatz: Es wird NIE automatisch bestellt. Vorschläge und Entwürfe entstehen
nur in der Software; versendet wird erst nach ausdrücklicher Bestätigung.
"""
import io
import smtplib
import ssl
import threading
from datetime import datetime
from email.message import EmailMessage

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from .config import CompanyConfig, Config
from .lager import RESERVED, book
from .models import (Company, Order, OrderItem, Product, PurchaseOrder,
                     PurchaseOrderItem, Supplier)

OPEN_PO = ("entwurf", "gesendet", "teilgeliefert")
PO_LABELS = {"entwurf": "Entwurf", "gesendet": "Gesendet", "teilgeliefert": "Teilweise geliefert",
             "geliefert": "Geliefert", "storniert": "Storniert"}


class PurchaseError(Exception):
    pass


def _reserved(s) -> dict:
    q = (select(OrderItem.sku, Order.company_id, func.sum(OrderItem.quantity))
         .join(Order).where(Order.status.in_(RESERVED)).group_by(OrderItem.sku, Order.company_id))
    return {(sku, cid): int(n) for sku, cid, n in s.execute(q).all()}


def _on_order(s, skip_auto: bool = False) -> dict:
    q = (select(PurchaseOrderItem.product_id,
                func.sum(PurchaseOrderItem.qty_ordered - PurchaseOrderItem.qty_received))
         .join(PurchaseOrder).where(PurchaseOrder.status.in_(OPEN_PO))
         .group_by(PurchaseOrderItem.product_id))
    if skip_auto:  # die vorbereiteten Entwürfe werden gerade neu berechnet
        q = q.where((PurchaseOrder.status != "entwurf") | PurchaseOrder.auto.is_not(True))
    return {pid: max(int(n or 0), 0) for pid, n in s.execute(q).all()}


def suggestions(s) -> list[dict]:
    """Artikel unter Mindestbestand, gruppiert nach Firma + Lieferant.
    Bereits bestellte oder im Entwurf befindliche Mengen werden mitgezählt."""
    reserved, on_order = _reserved(s), _on_order(s)
    products = s.scalars(select(Product).options(selectinload(Product.supplier))
                         .where(Product.min_stock > 0)).all()
    companies = {c.id: c for c in s.scalars(select(Company)).all()}
    groups: dict[tuple, dict] = {}
    for p in products:
        available = p.stock - reserved.get((p.sku, p.company_id), 0)
        ordered = on_order.get(p.id, 0)
        projected = available + ordered
        if projected > p.min_stock:
            continue
        qty = p.reorder_qty if p.reorder_qty > 0 else max(p.min_stock * 2 - projected, 1)
        key = (p.company_id, p.supplier_id)
        g = groups.setdefault(key, {"company": companies[p.company_id], "supplier": p.supplier,
                                    "lines": []})
        g["lines"].append({"product": p, "available": available, "on_order": ordered,
                           "qty": qty})
    return sorted(groups.values(), key=lambda g: (g["company"].name,
                                                  g["supplier"].name if g["supplier"] else "~"))


def _next_number(s, company: Company) -> str:
    prefix = f"B{datetime.now():%Y}-{company.key[:4].upper()}-"
    last = s.scalar(select(func.max(PurchaseOrder.number)).where(PurchaseOrder.number.like(prefix + "%")))
    n = int(last.rsplit("-", 1)[1]) + 1 if last else 1
    return f"{prefix}{n:04d}"


def create_draft(s, company_id: int, supplier_id: int) -> PurchaseOrder:
    group = next((g for g in suggestions(s) if g["company"].id == company_id
                  and g["supplier"] and g["supplier"].id == supplier_id), None)
    if not group:
        raise PurchaseError("Für diesen Lieferanten gibt es aktuell keine Vorschläge")
    company = s.get(Company, company_id)
    po = PurchaseOrder(company_id=company_id, supplier_id=supplier_id,
                       number=_next_number(s, company))
    for line in group["lines"]:
        p = line["product"]
        po.items.append(PurchaseOrderItem(product_id=p.id, sku=p.sku, name=p.name, ean=p.ean,
                                          supplier_sku=p.supplier_sku or "",
                                          unit_price=float(p.purchase_price or 0),
                                          qty_ordered=line["qty"]))
    s.add(po)
    s.commit()
    return po


def create_empty_draft(s, company_id: int, supplier_id: int) -> PurchaseOrder:
    po = PurchaseOrder(company_id=company_id, supplier_id=supplier_id,
                       number=_next_number(s, s.get(Company, company_id)))
    s.add(po)
    s.commit()
    return po


def load(s, po_id: int) -> PurchaseOrder:
    po = s.scalar(select(PurchaseOrder).options(
        selectinload(PurchaseOrder.items), selectinload(PurchaseOrder.supplier),
        selectinload(PurchaseOrder.company)).where(PurchaseOrder.id == po_id))
    if not po:
        raise PurchaseError("Bestellung nicht gefunden")
    return po


def update_draft(s, po_id: int, quantities: dict[int, int], note: str,
                 add_sku: str = "", add_qty: int = 0):
    po = load(s, po_id)
    if po.status != "entwurf":
        raise PurchaseError("Nur Entwürfe können geändert werden")
    for item in list(po.items):
        if item.id in quantities:
            if quantities[item.id] <= 0:
                po.items.remove(item)
            else:
                item.qty_ordered = quantities[item.id]
    po.note = note
    po.auto = False  # von Hand bearbeitet: nicht mehr überschreiben
    if add_sku and add_qty > 0:
        p = s.scalar(select(Product).where(Product.company_id == po.company_id,
                                           Product.sku == add_sku.strip()))
        if not p:
            raise PurchaseError(f"SKU {add_sku} gibt es bei dieser Firma nicht")
        po.items.append(PurchaseOrderItem(product_id=p.id, sku=p.sku, name=p.name, ean=p.ean,
                                          supplier_sku=p.supplier_sku or "",
                                          unit_price=float(p.purchase_price or 0),
                                          qty_ordered=add_qty))
    s.commit()


def render_pdf(po: PurchaseOrder, company_cfg: CompanyConfig | None) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                            topMargin=18 * mm, bottomMargin=18 * mm,
                            title=f"Bestellung {po.number}")
    st = getSampleStyleSheet()
    small = st["Normal"].clone("small", fontSize=9, leading=12)
    sender = [po.company.name] + (company_cfg.address if company_cfg else [])
    if company_cfg and company_cfg.email:
        sender.append(company_cfg.email)
    date = (po.sent_at or datetime.now()).strftime("%d.%m.%Y")
    story = [
        Paragraph("<br/>".join(sender), small), Spacer(1, 10 * mm),
        Paragraph(f"<b>An / To:</b> {po.supplier.name}", st["Normal"]), Spacer(1, 8 * mm),
        Paragraph(f"Bestellung / Purchase Order <b>{po.number}</b>", st["Heading2"]),
        Paragraph(f"Datum / Date: {date}", st["Normal"]), Spacer(1, 6 * mm),
    ]
    with_price = any(float(it.unit_price or 0) > 0 for it in po.items)
    head = ["Nr.", "Ihre Art.-Nr. / Your item", "Unsere Art.-Nr. / Our SKU",
            "Bezeichnung / Description", "Menge / Qty"]
    widths = [10 * mm, 30 * mm, 38 * mm, 74 * mm, 18 * mm]
    if with_price:
        head += ["Preis netto / Net price €"]
        widths = [10 * mm, 26 * mm, 36 * mm, 58 * mm, 18 * mm, 22 * mm]
    data = [[Paragraph(f"<b>{h}</b>", small) for h in head]]
    total_value = 0.0
    for i, it in enumerate(po.items, 1):
        row = [str(i), Paragraph(it.supplier_sku or "", small), Paragraph(it.sku, small),
               Paragraph((it.name or "") + (f"<br/>EAN {it.ean}" if it.ean else ""), small),
               str(it.qty_ordered)]
        if with_price:
            row.append(f"{float(it.unit_price or 0):.2f}")
            total_value += float(it.unit_price or 0) * it.qty_ordered
        data.append(row)
    last = ["", "", "", "Summe / Total", str(sum(it.qty_ordered for it in po.items))]
    if with_price:
        last.append(f"{total_value:.2f}")
    data.append(last)
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9), ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8ecf1")),
        ("LINEBELOW", (0, 0), (-1, -2), 0.3, colors.HexColor("#c5cbd3")),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.black),
        ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 9),
        ("ALIGN", (4, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.append(t)
    if po.note:
        story += [Spacer(1, 6 * mm), Paragraph("<b>Hinweis / Note:</b><br/>"
                                               + po.note.replace("\n", "<br/>"), st["Normal"])]
    story += [Spacer(1, 8 * mm), Paragraph(
        "Bitte bestätigen Sie die Bestellung mit Liefertermin. / "
        "Please confirm this order with the expected delivery date.", small)]
    doc.build(story)
    return buf.getvalue()


def send(cfg: Config, s, po_id: int, confirmed: bool) -> str:
    """Versendet die Bestellung per E-Mail. Nur mit ausdrücklicher Bestätigung."""
    if not confirmed:
        raise PurchaseError("Bitte bestätigen Sie, dass Sie die Bestellung geprüft haben")
    po = load(s, po_id)
    if po.status != "entwurf":
        raise PurchaseError("Diese Bestellung wurde bereits versendet")
    if not po.items:
        raise PurchaseError("Die Bestellung hat keine Positionen")
    if not po.supplier.email:
        raise PurchaseError(f"Beim Lieferanten {po.supplier.name} ist keine E-Mail hinterlegt")
    cc = next((c for c in cfg.companies if c.key == po.company.key), None)
    smtp = (cc.smtp if cc else {}) or {}
    if not smtp.get("host"):
        raise PurchaseError(f"Für {po.company.name} ist kein Mailversand (smtp) in config.yaml eingetragen")

    po.sent_at = datetime.utcnow()
    pdf = render_pdf(po, cc)
    msg = EmailMessage()
    msg["Subject"] = f"Bestellung / Purchase Order {po.number} – {po.company.name}"
    msg["From"] = smtp.get("from", cc.email)
    msg["To"] = po.supplier.email
    if cc.email:
        msg["Reply-To"] = cc.email
        msg["Bcc"] = cc.email  # Kopie an Sie selbst
    total = sum(i.qty_ordered for i in po.items)
    msg.set_content(
        f"Guten Tag,\n\nanbei unsere Bestellung {po.number} ({len(po.items)} Positionen, "
        f"{total} Stück).\nBitte bestätigen Sie den Eingang und den Liefertermin.\n\n"
        f"Dear Sir or Madam,\n\nplease find attached our purchase order {po.number} "
        f"({len(po.items)} lines, {total} pcs).\nPlease confirm receipt and the delivery date.\n\n"
        f"Mit freundlichen Grüßen / Kind regards\n{po.company.name}\n")
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename=f"{po.number}.pdf")

    port = int(smtp.get("port", 587))
    ctx = ssl.create_default_context()
    if smtp.get("ssl") or port == 465:
        server = smtplib.SMTP_SSL(smtp["host"], port, context=ctx, timeout=30)
    else:
        server = smtplib.SMTP(smtp["host"], port, timeout=30)
        server.starttls(context=ctx)
    with server:
        if smtp.get("user"):
            server.login(smtp["user"], smtp["password"])
        server.send_message(msg)

    po.status, po.sent_to = "gesendet", po.supplier.email
    s.commit()
    return po.supplier.email


def receive(s, po_id: int, received: dict[int, int]):
    """Wareneingang: gelieferte Mengen zum Bestand addieren."""
    po = load(s, po_id)
    if po.status not in ("gesendet", "teilgeliefert"):
        raise PurchaseError("Wareneingang nur für versendete Bestellungen")
    for item in po.items:
        n = received.get(item.id, 0)
        if n <= 0:
            continue
        item.qty_received += n
        if item.product_id:
            book(s, s.get(Product, item.product_id), n, "Wareneingang", f"Einkauf {po.id}")
    done = all(i.qty_received >= i.qty_ordered for i in po.items)
    po.status = "geliefert" if done else "teilgeliefert"
    s.commit()


def cancel(s, po_id: int):
    po = load(s, po_id)
    if po.status not in ("entwurf", "gesendet"):
        raise PurchaseError("Nur Entwürfe oder noch nicht gelieferte Bestellungen können storniert werden")
    po.status = "storniert"
    s.commit()


_auto_lock = threading.Lock()


def refresh_auto_drafts(s) -> int:
    """Bestellentwürfe für alles bereitlegen, was bald ausgeht. Gesendet wird nie etwas.
    Gibt die Zahl der bereitliegenden automatischen Entwürfe zurück."""
    from .auswertung import planning
    with _auto_lock:
        old = {(po.company_id, po.supplier_id): po for po in s.scalars(
            select(PurchaseOrder).options(selectinload(PurchaseOrder.items))
            .where(PurchaseOrder.status == "entwurf", PurchaseOrder.auto.is_(True)))}
        count = 0
        for company in s.scalars(select(Company)).all():
            due = [r for r in planning(s, company.id, skip_auto=True) if r["faellig"] and r["lieferant_id"]]
            for supplier_id in {r["lieferant_id"] for r in due}:
                po = old.pop((company.id, supplier_id), None)
                if po is None:
                    po = PurchaseOrder(company_id=company.id, supplier_id=supplier_id, auto=True,
                                       number=_next_number(s, company))
                    s.add(po)
                po.items.clear()
                for r in (r for r in due if r["lieferant_id"] == supplier_id):
                    p = s.get(Product, r["id"])
                    po.items.append(PurchaseOrderItem(
                        product_id=p.id, sku=p.sku, name=p.name, ean=p.ean or "", supplier_sku=p.supplier_sku or "",
                        unit_price=float(p.purchase_price or 0), qty_ordered=r["vorschlag"]))
                s.flush()
                count += 1
        for po in old.values():  # nicht mehr nötig
            s.delete(po)
        s.commit()
        return count
