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
            from reportlab.graphics.barcode import code128
            story += [PageBreak(), Paragraph(f"Packzettel {_esc(o.external_id)}", h),
                      code128.Code128(o.external_id[:40], barHeight=10 * mm, barWidth=0.9),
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


def delivery_notes(cfg, s, order_ids: list[int]) -> dict[int, bytes]:
    """Lieferschein je Bestellung (Briefkopf der Firma, Lieferadresse, Artikel ohne Preise)."""
    orders = s.scalars(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                       .where(Order.id.in_(order_ids))).all()
    st = getSampleStyleSheet()
    n = st["Normal"].clone("n", fontSize=10, leading=13)
    small = st["Normal"].clone("s", fontSize=8, leading=10)
    h = st["Heading2"].clone("h", fontSize=16, spaceAfter=4)
    out = {}
    for o in orders:
        cc = next((c for c in cfg.companies if o.company and c.key == o.company.key), None)
        inv = (cc.invoice if cc else {}) or {}
        sender = " · ".join(x for x in [o.company.name if o.company else "", inv.get("street", ""),
                                         f"{inv.get('zip', '')} {inv.get('city', '')}".strip()] if x)
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=22 * mm, rightMargin=18 * mm, topMargin=18 * mm,
                                bottomMargin=20 * mm, title=f"Lieferschein {o.external_id}")
        addr = "<br/>".join(_esc(x) for x in [o.ship_name, o.ship_company, o.ship_street, o.ship_street2,
                                               f"{o.ship_zip} {o.ship_city}",
                                               o.ship_country if o.ship_country != "DE" else ""] if x)
        meta = Table([["Bestellnummer", o.external_id], ["Bestelldatum", f"{o.order_date:%d.%m.%Y}"],
                      ["Lieferdatum", f"{datetime.now():%d.%m.%Y}"], ["Verkauft über", (o.channel or "").capitalize()]],
                     colWidths=[32 * mm, 50 * mm], style=TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9)]))
        from reportlab.graphics.barcode import code128
        bc = code128.Code128(o.external_id[:40], barHeight=12 * mm, barWidth=0.9)
        meta = Table([[meta], [bc]], style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        head = Table([[Paragraph(f"<font size=7>{_esc(sender)}</font><br/><br/>{addr}", n), meta]],
                     colWidths=[95 * mm, 75 * mm], style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
        rows = [["Menge", "Artikelnummer", "Artikel"]]
        for i in o.items:
            rows.append([str(i.quantity), Paragraph(_esc(i.sku), n), Paragraph(_esc(i.title)[:200], n)])
        grid = TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black), ("LINEBELOW", (0, 1), (-1, -1), 0.3, colors.lightgrey),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("FONTSIZE", (0, 0), (-1, -1), 10)])
        story = [head, Spacer(1, 14 * mm), Paragraph("Lieferschein", h), Spacer(1, 3 * mm),
                 Table(rows, colWidths=[16 * mm, 42 * mm, 112 * mm], repeatRows=1, style=grid), Spacer(1, 10 * mm),
                 Paragraph("Vielen Dank für Ihre Bestellung! Bei Fragen erreichen Sie uns unter "
                           f"{_esc(cc.email if cc else '')}.", n)]
        if inv.get("footer"):
            story += [Spacer(1, 8 * mm), Paragraph(_esc(inv["footer"]).replace("\n", "<br/>"), small)]
        doc.build(story)
        out[o.id] = buf.getvalue()
    return out
