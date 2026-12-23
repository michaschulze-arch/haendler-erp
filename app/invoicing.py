"""Rechnungen: Nummernkreis je Firma, Steuer, PDF mit eingebetteter E-Rechnung (ZUGFeRD/Factur-X
EN 16931), unveränderbares Archiv, Rechnungskorrektur, Zustellung an Kunden.

Grundsätze (GoBD):
- Nummern fortlaufend und lückenlos je Firma und Jahr, z. B. RE-SCHU-2026-00001.
- Eine ausgestellte Rechnung wird nie geändert oder gelöscht. Fehler werden mit einer
  Rechnungskorrektur (eigene Nummer, Bezug auf das Original) ausgeglichen.
- PDF und Prüfsumme (SHA-256) werden gespeichert; Aufbewahrung mind. 8 Jahre.
"""
import hashlib
import io
import os
import smtplib
import ssl
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .config import Config
from .models import Company, Invoice, InvoiceCounter, Order

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
INVOICE_DIR = DATA_DIR / "rechnungen"
BERLIN = ZoneInfo("Europe/Berlin")
CENT = Decimal("0.01")

# Normalsteuersätze EU (Stand Ende 2026, bitte bei Änderungen in config.yaml überschreiben)
EU_VAT = {"DE": 19, "AT": 20, "BE": 21, "BG": 20, "HR": 25, "CY": 19, "CZ": 21, "DK": 25,
          "EE": 24, "FI": 25.5, "FR": 20, "GR": 24, "HU": 27, "IE": 23, "IT": 22, "LV": 21,
          "LT": 21, "LU": 17, "MT": 18, "NL": 21, "PL": 23, "PT": 23, "RO": 21, "SK": 23,
          "SI": 22, "ES": 21, "SE": 25}
EXPORT_NOTE = "Steuerfreie Ausfuhrlieferung gemäß § 4 Nr. 1a i. V. m. § 6 UStG."


class InvoiceError(Exception):
    pass


def D(x) -> Decimal:
    return Decimal(str(x or 0)).quantize(CENT, ROUND_HALF_UP)


def tax_for(country: str, inv_cfg: dict) -> tuple[Decimal, str, str]:
    """(Steuersatz, EN16931-Kategorie, Hinweis) für das Lieferland."""
    country = (country or "DE").upper()
    rates = {**EU_VAT, **{k.upper(): v for k, v in (inv_cfg.get("vat_rates") or {}).items()}}
    if country == "DE":
        return Decimal(str(rates["DE"])), "S", ""
    if country in rates:
        if inv_cfg.get("oss", True):
            return Decimal(str(rates[country])), "S", ""
        return Decimal(str(rates["DE"])), "S", ""
    return Decimal("0"), "G", EXPORT_NOTE


def build_lines(order, rate: Decimal) -> tuple[list[dict], list[dict], Decimal, Decimal, Decimal]:
    """Positionen aus den Bruttopreisen der Bestellung. Versandkosten/Rabatt = Differenz zur Summe."""
    lines = []
    for it in order.items:
        gross = D(Decimal(str(it.unit_price)) * it.quantity)
        lines.append({"sku": it.sku, "title": it.title or it.sku, "qty": it.quantity,
                      "unit_gross": str(D(it.unit_price)), "gross": gross})
    diff = D(order.total) - sum((l["gross"] for l in lines), Decimal("0"))
    if diff > 0:
        lines.append({"sku": "", "title": "Versandkosten", "qty": 1, "unit_gross": str(diff), "gross": diff})
    elif diff < 0:
        lines.append({"sku": "", "title": "Rabatt", "qty": 1, "unit_gross": str(diff), "gross": diff})

    gross_total = sum((l["gross"] for l in lines), Decimal("0"))
    net_total = D(gross_total / (1 + rate / 100))
    tax_total = gross_total - net_total
    # Netto je Zeile; Rundungsdifferenz auf die größte Zeile, damit die Summen exakt stimmen
    for l in lines:
        l["net"] = D(l["gross"] / (1 + rate / 100))
    rest = net_total - sum((l["net"] for l in lines), Decimal("0"))
    if lines and rest:
        max(lines, key=lambda l: abs(l["gross"]))["net"] += rest
    for l in lines:
        l["rate"] = str(rate)
        l["gross"], l["net"] = str(l["gross"]), str(l["net"])
    taxes = [{"rate": str(rate), "net": str(net_total), "tax": str(tax_total)}]
    return lines, taxes, net_total, tax_total, gross_total


def _next_number(s, company: Company, prefix: str, year: int) -> str:
    q = select(InvoiceCounter).where(InvoiceCounter.company_id == company.id, InvoiceCounter.year == year)
    counter = s.scalar(q.with_for_update())  # sperrt die Zeile -> keine doppelten Nummern
    if counter is None:
        counter = InvoiceCounter(company_id=company.id, year=year, last=0)
        s.add(counter)
    counter.last += 1
    s.flush()
    return f"{prefix}{company.key[:4].upper()}-{year}-{counter.last:05d}"


def _company_cfg(cfg: Config, key: str):
    cc = next((c for c in cfg.companies if c.key == key), None)
    if not cc:
        raise InvoiceError(f"Firma {key} nicht in config.yaml")
    inv = cc.invoice or {}
    missing = [f for f in ("vat_id", "street", "zip", "city") if not inv.get(f)]
    if missing:
        raise InvoiceError(f"Rechnungsdaten für {cc.name} unvollständig (config.yaml → invoice): {', '.join(missing)}")
    return cc, inv


# ---------------------------------------------------------------- PDF

def _money(x) -> str:
    return f"{Decimal(str(x)):,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def render_pdf(inv: Invoice, company_name: str, inv_cfg: dict, order_ref: str, channel: str,
               corrects_number: str = "") -> bytes:
    buf = io.BytesIO()
    st = getSampleStyleSheet()
    small = st["Normal"].clone("s", fontSize=8, leading=10)
    norm = st["Normal"].clone("n", fontSize=10, leading=13)
    sign = -1 if inv.kind == "korrektur" else 1
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=22 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=30 * mm,
                            title=f"{'Rechnungskorrektur' if sign < 0 else 'Rechnung'} {inv.number}",
                            author=company_name)
    seller_line = f"{company_name} · {inv_cfg['street']} · {inv_cfg['zip']} {inv_cfg['city']}"
    c = inv.customer
    addr = "<br/>".join(x for x in [c.get("name"), c.get("company"), c.get("street"), c.get("street2"),
                                    f"{c.get('zip', '')} {c.get('city', '')}",
                                    c.get("country") if c.get("country") != "DE" else ""] if x)
    title = "Rechnungskorrektur" if sign < 0 else "Rechnung"
    meta = [["Rechnungsnummer", inv.number],
            ["Rechnungsdatum", inv.invoice_date.strftime("%d.%m.%Y")],
            ["Liefer-/Leistungsdatum", inv.service_date.strftime("%d.%m.%Y")],
            ["Bestellnummer", order_ref], ["Verkauft über", channel]]
    if corrects_number:
        meta.insert(1, ["Korrigiert Rechnung", corrects_number])
    head = Table([[Paragraph(f"<font size=7 color='#666666'>{seller_line}</font><br/><br/>{addr}", norm),
                   Table(meta, colWidths=[38 * mm, 42 * mm],
                         style=[("FONT", (0, 0), (-1, -1), "Helvetica", 9),
                                ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#555555")),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 1), ("TOPPADDING", (0, 0), (-1, -1), 1)])]],
                 colWidths=[90 * mm, 80 * mm], style=[("VALIGN", (0, 0), (-1, -1), "TOP")])
    story = [Paragraph(f"<b>{company_name}</b>", st["Heading2"]), Spacer(1, 6 * mm), head,
             Spacer(1, 12 * mm), Paragraph(f"<b>{title} {inv.number}</b>", st["Heading2"]), Spacer(1, 3 * mm)]

    data = [["Pos.", "Artikel", "Menge", "Einzelpreis", "USt.", "Gesamt"]]
    for i, l in enumerate(inv.lines, 1):
        art = l["title"] + (f"<br/><font size=7 color='#666666'>Art.-Nr. {l['sku']}</font>" if l["sku"] else "")
        data.append([str(i), Paragraph(art, small), str(l["qty"]), _money(sign * Decimal(l["unit_gross"])),
                     f"{Decimal(l['rate']):g} %", _money(sign * Decimal(l["gross"]))])
    t = Table(data, colWidths=[10 * mm, 78 * mm, 14 * mm, 26 * mm, 14 * mm, 28 * mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8.5), ("FONT", (0, 1), (-1, -1), "Helvetica", 8.5),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef1f5")),
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.HexColor("#cfd5dc")),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [t, Spacer(1, 4 * mm)]

    sums = []
    for tx in inv.taxes:
        sums.append([f"Nettobetrag ({Decimal(tx['rate']):g} % USt.)", _money(sign * Decimal(tx["net"]))])
        sums.append([f"Umsatzsteuer {Decimal(tx['rate']):g} %", _money(sign * Decimal(tx["tax"]))])
    sums.append(["Gesamtbetrag", _money(sign * Decimal(str(inv.gross)))])
    story.append(Table(sums, colWidths=[60 * mm, 30 * mm], hAlign="RIGHT", style=[
        ("FONT", (0, 0), (-1, -1), "Helvetica", 9), ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 10), ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.black)]))
    story.append(Spacer(1, 8 * mm))
    notes = []
    if inv.tax_note:
        notes.append(inv.tax_note)
    notes.append("Der Betrag wird erstattet." if sign < 0 else
                 inv_cfg.get("payment_note", "Der Rechnungsbetrag wurde bereits bezahlt."))
    if inv_cfg.get("text"):
        notes.append(inv_cfg["text"])
    story += [Paragraph(n, norm) for n in notes]

    footer = [f"{company_name} · {inv_cfg['street']} · {inv_cfg['zip']} {inv_cfg['city']}",
              " · ".join(x for x in [f"USt-IdNr.: {inv_cfg['vat_id']}",
                                      f"Steuernummer: {inv_cfg['tax_number']}" if inv_cfg.get("tax_number") else ""] if x)]
    footer += inv_cfg.get("footer", [])

    def draw_footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#555555"))
        y = 20 * mm
        for line in footer:
            canvas.drawCentredString(A4[0] / 2, y, line)
            y -= 3.3 * mm
        canvas.restoreState()

    doc.build(story, onFirstPage=draw_footer, onLaterPages=draw_footer)
    return buf.getvalue()


# ---------------------------------------------------------------- E-Rechnung

def build_xml(inv: Invoice, company_name: str, inv_cfg: dict, order_ref: str, corrects_number: str = "") -> bytes:
    from drafthorse.models.accounting import ApplicableTradeTax
    from drafthorse.models.document import Document
    from drafthorse.models.note import IncludedNote
    from drafthorse.models.party import TaxRegistration
    from drafthorse.models.tradelines import LineItem

    is_corr = inv.kind == "korrektur"
    doc = Document()
    doc.context.guideline_parameter.id = "urn:cen.eu:en16931:2017"
    doc.header.id = inv.number
    doc.header.type_code = "381" if is_corr else "380"  # 381 = Gutschrift/Korrektur
    doc.header.issue_date_time = inv.invoice_date.date()
    if inv.tax_note:
        note = IncludedNote()
        note.content = inv.tax_note
        doc.header.notes.add(note)

    seller = doc.trade.agreement.seller
    seller.name = company_name
    seller.address.line_one = inv_cfg["street"]
    seller.address.postcode = inv_cfg["zip"]
    seller.address.city_name = inv_cfg["city"]
    seller.address.country_id = "DE"
    seller.tax_registrations.add(TaxRegistration(id=("VA", inv_cfg["vat_id"])))
    if inv_cfg.get("tax_number"):
        seller.tax_registrations.add(TaxRegistration(id=("FC", inv_cfg["tax_number"])))

    c = inv.customer
    buyer = doc.trade.agreement.buyer
    buyer.name = c.get("company") or c.get("name") or "Endkunde"
    buyer.address.line_one = c.get("street") or ""
    buyer.address.postcode = c.get("zip") or ""
    buyer.address.city_name = c.get("city") or ""
    buyer.address.country_id = (c.get("country") or "DE").upper()
    doc.trade.agreement.buyer_order.issuer_assigned_id = order_ref[:35]
    doc.trade.delivery.event.occurrence = inv.service_date.date()
    if is_corr and corrects_number:
        doc.trade.settlement.invoice_referenced_document.issuer_assigned_id = corrects_number

    cur = inv.currency
    doc.trade.settlement.currency_code = cur
    doc.trade.settlement.payment_means.type_code = "ZZZ"  # bereits über den Marktplatz bezahlt

    category = "G" if Decimal(inv.lines[0]["rate"]) == 0 else "S"
    for i, l in enumerate(inv.lines, 1):
        net = Decimal(l["net"])
        qty = Decimal(l["qty"])
        li = LineItem()
        li.document.line_id = str(i)
        li.product.name = l["title"][:200]
        if l["sku"]:
            li.product.seller_assigned_id = l["sku"]
        if net < 0:  # Rabattzeile: negative Menge, Preis positiv (BR-27)
            qty, net_price = -qty, -net / Decimal(l["qty"])
        else:
            net_price = net / qty
        li.agreement.net.amount = net_price.quantize(Decimal("0.0001"))
        li.delivery.billed_quantity = (qty, "H87")
        li.settlement.trade_tax.type_code = "VAT"
        li.settlement.trade_tax.category_code = category
        li.settlement.trade_tax.rate_applicable_percent = Decimal(l["rate"])
        li.settlement.monetary_summation.total_amount = net
        doc.trade.items.add(li)

    for tx in inv.taxes:
        t = ApplicableTradeTax()
        t.calculated_amount = Decimal(tx["tax"])
        t.basis_amount = Decimal(tx["net"])
        t.type_code = "VAT"
        t.category_code = category
        if category == "G":
            t.exemption_reason = "Ausfuhrlieferung"
            t.exemption_reason_code = "VATEX-EU-G"
        t.rate_applicable_percent = Decimal(tx["rate"])
        doc.trade.settlement.trade_tax.add(t)

    ms = doc.trade.settlement.monetary_summation
    ms.line_total = sum((Decimal(l["net"]) for l in inv.lines), Decimal("0"))
    ms.charge_total = Decimal("0.00")
    ms.allowance_total = Decimal("0.00")
    ms.tax_basis_total = Decimal(str(inv.net))
    ms.tax_total = (Decimal(str(inv.tax)), cur)
    ms.grand_total = Decimal(str(inv.gross))
    ms.prepaid_total = Decimal(str(inv.gross))
    ms.due_amount = Decimal("0.00")
    return doc.serialize(schema="FACTUR-X_EN16931")


def _embed(pdf: bytes, xml: bytes) -> bytes:
    from facturx import generate_from_binary
    return generate_from_binary(pdf, xml, flavor="factur-x", level="en16931", check_xsd=True,
                                lang="de-DE")


# ---------------------------------------------------------------- Erstellen

def _store(inv: Invoice, company_key: str, pdf: bytes) -> None:
    folder = INVOICE_DIR / company_key / str(inv.invoice_date.year)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{inv.number}.pdf"
    if path.exists():
        raise InvoiceError(f"Archivdatei {path.name} existiert bereits – wird nicht überschrieben")
    path.write_bytes(pdf)
    os.chmod(path, 0o444)  # schreibgeschützt
    inv.pdf_path, inv.sha256 = str(path), hashlib.sha256(pdf).hexdigest()


def create_invoice(cfg: Config, s, order_id: int) -> Invoice:
    o = s.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                 .where(Order.id == order_id))
    acc = next((a for a in cfg.accounts if a.key == o.account_key), None)
    if not acc or not acc.invoices:
        raise InvoiceError(f"{o.external_id}: Für dieses Konto werden keine Rechnungen erstellt")
    if o.invoice_id:
        raise InvoiceError(f"{o.external_id}: Rechnung {o.invoice_number} gibt es bereits")
    if o.status == "storniert":
        raise InvoiceError(f"{o.external_id}: Bestellung ist storniert")
    if not o.items:
        raise InvoiceError(f"{o.external_id}: Bestellung hat keine Positionen")
    cc, inv_cfg = _company_cfg(cfg, o.company.key)
    rate, _cat, note = tax_for(o.ship_country, inv_cfg)
    lines, taxes, net, tax, gross = build_lines(o, rate)

    now = datetime.now(BERLIN).replace(tzinfo=None)
    shipped = o.shipped_at or o.label_created_at
    service = (shipped.replace(tzinfo=timezone.utc).astimezone(BERLIN).replace(tzinfo=None)
               if shipped else now)
    inv = Invoice(company_id=o.company_id, order_id=o.id, kind="rechnung",
                  number=_next_number(s, o.company, inv_cfg.get("prefix", "RE-"), now.year),
                  invoice_date=now, service_date=service,
                  customer={"name": o.ship_name or o.buyer_name, "company": o.ship_company,
                            "street": o.ship_street, "street2": o.ship_street2, "zip": o.ship_zip,
                            "city": o.ship_city, "country": o.ship_country, "email": o.buyer_email},
                  lines=lines, taxes=taxes, net=net, tax=tax, gross=gross, currency=o.currency,
                  tax_note=note, pdf_path="", sha256="")
    pdf = render_pdf(inv, o.company.name, inv_cfg, o.external_id, acc.name)
    pdf = _embed(pdf, build_xml(inv, o.company.name, inv_cfg, o.external_id))
    _store(inv, o.company.key, pdf)
    s.add(inv)
    s.flush()
    o.invoice_id, o.invoice_number = inv.id, inv.number
    s.commit()
    return inv


def _partial_lines(orig: Invoice, items: dict, shipping: bool):
    """Positionen einer Teil-Korrektur (Retoure einzelner Artikel), Steuersatz wie in der Rechnung."""
    rate = Decimal(str((orig.taxes or [{}])[0].get("rate", "19")))
    lines = []
    for l in orig.lines:
        if l.get("sku") and items.get(l["sku"]):
            qty = min(int(items[l["sku"]]), int(l.get("qty") or 0))
            if qty > 0:
                unit = Decimal(str(l["unit_gross"]))
                lines.append({"sku": l["sku"], "title": l["title"], "qty": qty, "unit_gross": str(unit), "gross": D(unit * qty)})
        elif shipping and l.get("title") == "Versandkosten":
            lines.append({**l, "gross": D(Decimal(str(l["gross"])))})
    if not lines:
        raise InvoiceError("Keine der zurückgegebenen Positionen steht auf der Rechnung")
    gross = sum((l["gross"] for l in lines), Decimal("0"))
    net = D(gross / (1 + rate / 100))
    for l in lines:
        l["net"] = D(l["gross"] / (1 + rate / 100))
    rest = net - sum((l["net"] for l in lines), Decimal("0"))
    if rest:
        max(lines, key=lambda l: abs(l["gross"]))["net"] += rest
    for l in lines:
        l["rate"], l["gross"], l["net"] = str(rate), str(l["gross"]), str(l["net"])
    return lines, [{"rate": str(rate), "net": str(net), "tax": str(gross - net)}], net, gross - net, gross


def create_correction(cfg: Config, s, invoice_id: int, items: dict | None = None, shipping: bool = False) -> Invoice:
    """Rechnungskorrektur zu einer Rechnung: vollständig (Storno) oder – mit items {sku: menge} – nur für
    zurückgegebene Artikel (Teilgutschrift bei Retouren)."""
    orig = s.scalar(select(Invoice).options(selectinload(Invoice.company)).where(Invoice.id == invoice_id))
    if orig.kind != "rechnung":
        raise InvoiceError("Nur Rechnungen können korrigiert werden")
    existing = s.scalars(select(Invoice).where(Invoice.corrects_id == orig.id)).all()
    if existing and (not items or any(Decimal(str(e.gross)) >= Decimal(str(orig.gross)) for e in existing)):
        raise InvoiceError(f"Zu {orig.number} gibt es bereits eine Rechnungskorrektur")
    if items:
        p_lines, p_taxes, p_net, p_tax, p_gross = _partial_lines(orig, items, shipping)
        if sum((Decimal(str(e.gross)) for e in existing), Decimal("0")) + p_gross > Decimal(str(orig.gross)):
            raise InvoiceError("Die Gutschriften wären höher als die Rechnung")
    cc, inv_cfg = _company_cfg(cfg, orig.company.key)
    o = s.get(Order, orig.order_id) if orig.order_id else None
    now = datetime.now(BERLIN).replace(tzinfo=None)
    corr = Invoice(company_id=orig.company_id, order_id=orig.order_id, kind="korrektur", corrects_id=orig.id,
                   number=_next_number(s, orig.company, inv_cfg.get("prefix_correction", "RK-"), now.year),
                   invoice_date=now, service_date=orig.service_date, customer=orig.customer,
                   lines=p_lines if items else orig.lines, taxes=p_taxes if items else orig.taxes,
                   net=p_net if items else orig.net, tax=p_tax if items else orig.tax,
                   gross=p_gross if items else orig.gross,
                   currency=orig.currency, tax_note=orig.tax_note, pdf_path="", sha256="")
    ref = o.external_id if o else orig.number
    acc_name = next((a.name for a in cfg.accounts if o and a.key == o.account_key), "")
    pdf = render_pdf(corr, orig.company.name, inv_cfg, ref, acc_name, corrects_number=orig.number)
    pdf = _embed(pdf, build_xml(corr, orig.company.name, inv_cfg, ref, corrects_number=orig.number))
    _store(corr, orig.company.key, pdf)
    s.add(corr)
    if o and not items:
        o.invoice_id, o.invoice_number = None, None  # neue Rechnung wieder möglich
    s.commit()
    return corr


# ---------------------------------------------------------------- Zustellung

def deliver(cfg: Config, s, invoice_id: int) -> str:
    """Rechnung zustellen: per E-Mail, Upload zu Amazon oder an die Shopify-Bestellung (je nach Konto)."""
    from .connectors import get_connector
    inv = s.scalar(select(Invoice).options(selectinload(Invoice.company)).where(Invoice.id == invoice_id))
    o = s.get(Order, inv.order_id) if inv.order_id else None
    acc = next((a for a in cfg.accounts if o and a.key == o.account_key), None)
    if not acc or acc.invoice_delivery == "keine":
        raise InvoiceError("Für dieses Konto ist keine Zustellung eingestellt")
    pdf = Path(inv.pdf_path).read_bytes()
    try:
        mode, done = acc.invoice_delivery, []
        if mode in ("email", "email+shopify_upload") and not (mode != "email" and inv.emailed_at):
            to = inv.customer.get("email")
            if not to:
                raise InvoiceError("Keine Kunden-E-Mail vorhanden")
            _send_mail(cfg, inv, to, pdf)
            inv.emailed_at, inv.last_error = datetime.utcnow(), None
            s.commit()  # bei Fehler danach nicht erneut mailen
            done.append(f"an {to} gesendet")
        if mode == "amazon_upload":
            get_connector("amazon", acc.credentials).upload_invoice(
                o, inv.number, pdf, inv.kind == "korrektur", str(inv.gross), str(inv.tax))
            inv.uploaded_at, inv.last_error = datetime.utcnow(), None
            done.append("an Amazon hochgeladen")
        if mode == "kaufland_upload":
            if acc.channel != "kaufland":
                raise InvoiceError("Upload zu Kaufland geht nur bei Kaufland-Konten")
            get_connector("kaufland", acc.credentials).upload_invoice(
                o, inv.number, pdf, inv.kind == "korrektur", str(inv.gross), str(inv.tax))
            inv.uploaded_at, inv.last_error = datetime.utcnow(), None
            done.append("zu Kaufland hochgeladen")
        if mode in ("shopify_upload", "email+shopify_upload"):
            if acc.channel != "shopify":
                raise InvoiceError("Upload zu Shopify geht nur bei Shopify-Konten")
            shop = get_connector("shopify", acc.credentials)
            shop.upload_invoice(o, inv.number, pdf, inv.kind == "korrektur", str(inv.gross), str(inv.tax))
            if inv.kind != "korrektur":
                from . import packliste
                shop.upload_delivery_note(o, packliste.delivery_notes(cfg, s, [o.id])[o.id])
            inv.uploaded_at, inv.last_error = datetime.utcnow(), None
            done.append("an die Shopify-Bestellung gehängt")
        msg = ", ".join(done)
    except Exception as e:
        inv.last_error = str(e)[:2000]
        s.commit()
        raise
    s.commit()
    return msg


def _send_mail(cfg: Config, inv: Invoice, to: str, pdf: bytes):
    cc = next(c for c in cfg.companies if c.key == inv.company.key)
    smtp = cc.smtp or {}
    if not smtp.get("host"):
        raise InvoiceError(f"Für {cc.name} ist kein Mailversand (smtp) eingetragen")
    title = "Rechnungskorrektur" if inv.kind == "korrektur" else "Rechnung"
    msg = EmailMessage()
    msg["Subject"] = f"Ihre {title} {inv.number} – {cc.name}"
    msg["From"] = smtp.get("from", cc.email)
    msg["To"] = to
    if cc.email:
        msg["Reply-To"] = cc.email
    msg.set_content(f"Guten Tag,\n\nvielen Dank für Ihre Bestellung. Anbei erhalten Sie Ihre {title} "
                    f"{inv.number} als PDF.\n\nMit freundlichen Grüßen\n{cc.name}\n")
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename=f"{inv.number}.pdf")
    port = int(smtp.get("port", 587))
    ctx = ssl.create_default_context()
    server = (smtplib.SMTP_SSL(smtp["host"], port, context=ctx, timeout=30) if smtp.get("ssl") or port == 465
              else smtplib.SMTP(smtp["host"], port, timeout=30))
    with server:
        if not isinstance(server, smtplib.SMTP_SSL):
            server.starttls(context=ctx)
        if smtp.get("user"):
            server.login(smtp["user"], smtp["password"])
        server.send_message(msg)
