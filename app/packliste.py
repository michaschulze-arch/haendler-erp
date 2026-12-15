"""Pickliste (Sammelliste aller Artikel) und Packzettel je Bestellung – für den Stapeldruck."""
import io
from collections import defaultdict
from datetime import datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .models import Order, Product


def _esc(t) -> str:
    return str(t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build(s, order_ids: list[int], with_slips: bool = True) -> bytes:
    orders = s.scalars(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                       .where(Order.id.in_(order_ids)).order_by(Order.order_date)).all()
    skus = {i.sku for o in orders for i in o.items if i.sku}
    prods = {(p.company_id, p.sku): p for p in s.scalars(select(Product).where(Product.sku.in_(skus)))} if skus else {}
    st = getSampleStyleSheet()
    n = st["Normal"].clone("n", fontSize=9.5, leading=12)
    h = st["Heading2"].clone("h", fontSize=14, spaceAfter=6)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title="Pickliste")
    grid = TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
                       ("VALIGN", (0, 0), (-1, -1), "TOP"), ("FONTSIZE", (0, 0), (-1, -1), 9.5)])

    # 1) Pickliste: jede Artikelnummer einmal, mit Summe und Lagerplatz
    pick = defaultdict(lambda: {"qty": 0, "title": "", "orders": 0, "loc": ""})
    for o in orders:
        for i in o.items:
            key = i.sku or i.title
            pick[key]["qty"] += int(i.quantity or 0)
            pick[key]["orders"] += 1
            p = prods.get((o.company_id, i.sku))
            pick[key]["title"] = (p.name if p and p.name else i.title)[:90]
            pick[key]["loc"] = getattr(p, "location", "") or "" if p else ""
    rows = [["✓", "Menge", "Artikelnummer", "Artikel", "Lagerplatz"]]
    for key, v in sorted(pick.items(), key=lambda kv: (kv[1]["loc"], kv[0])):
        rows.append(["☐", str(v["qty"]), Paragraph(_esc(key), n), Paragraph(_esc(v["title"]), n), _esc(v["loc"])])
    story = [Paragraph(f"Pickliste – {len(orders)} Bestellungen – {datetime.now():%d.%m.%Y %H:%M}", h),
             Paragraph(f"{sum(v['qty'] for v in pick.values())} Artikel insgesamt", n), Spacer(1, 4 * mm),
             Table(rows, colWidths=[8 * mm, 14 * mm, 38 * mm, 98 * mm, 22 * mm], repeatRows=1, style=grid)]

    # 2) Packzettel je Bestellung (ohne Preise – kann ins Paket)
    if with_slips:
        for o in orders:
            story += [PageBreak(), Paragraph(f"Packzettel {_esc(o.external_id)}", h),
                      Paragraph(f"{_esc(o.company.name if o.company else '')} · Bestellt am {o.order_date:%d.%m.%Y} · "
                                f"{_esc(o.channel).capitalize()}", n), Spacer(1, 4 * mm),
                      Paragraph("<br/>".join(_esc(x) for x in [o.ship_name, o.ship_company, o.ship_street, o.ship_street2,
                                                               f"{o.ship_zip} {o.ship_city}",
                                                               o.ship_country if o.ship_country != "DE" else ""] if x), n),
                      Spacer(1, 6 * mm)]
            r = [["✓", "Menge", "Artikelnummer", "Artikel"]]
            for i in o.items:
                r.append(["☐", str(i.quantity), Paragraph(_esc(i.sku), n), Paragraph(_esc(i.title)[:160], n)])
            story.append(Table(r, colWidths=[8 * mm, 14 * mm, 40 * mm, 118 * mm], repeatRows=1, style=grid))
            if o.note:
                story += [Spacer(1, 4 * mm), Paragraph("<b>Notiz:</b> " + _esc(o.note).replace("\n", "<br/>"), n)]
            if o.tags:
                story += [Spacer(1, 2 * mm), Paragraph("<b>Merkmale:</b> " + _esc(o.tags), n)]
    doc.build(story)
    return buf.getvalue()
