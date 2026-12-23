"""Pflichtangaben je Artikel: Produktsicherheit (GPSR), Textilkennzeichnung, Zoll."""
import csv
import html
import io

from sqlalchemy import select

from .models import Product

FIELDS = [
    ("hersteller_name", "Hersteller (Name)"), ("hersteller_anschrift", "Hersteller (Postanschrift)"),
    ("hersteller_kontakt", "Hersteller (E-Mail oder Webadresse)"),
    ("eu_name", "Verantwortliche Person in der EU (nur falls Hersteller außerhalb)"),
    ("eu_anschrift", "EU-Person (Postanschrift)"), ("eu_kontakt", "EU-Person (E-Mail oder Webadresse)"),
    ("material", "Material (z. B. 80 % Baumwolle, 17 % Polyamid, 3 % Elasthan)"), ("pflege", "Pflegehinweise"),
    ("sicherheit", "Warn- und Sicherheitshinweise"), ("ursprungsland", "Ursprungsland (z. B. TR)"),
    ("zolltarif", "Zolltarifnummer"),
]
REQUIRED = ("hersteller_name", "hersteller_anschrift", "hersteller_kontakt")
_PUBLIC = [("Material", "material"), ("Pflege", "pflege"), ("Sicherheitshinweise", "sicherheit")]


def lines(data: dict) -> list[tuple[str, str]]:
    """Was Käufer sehen müssen, als (Überschrift, Text)."""
    data = data or {}
    out = []
    for title, prefix in (("Hersteller", "hersteller"), ("Verantwortliche Person in der EU", "eu")):
        parts = [data.get(f"{prefix}_{k}", "") for k in ("name", "anschrift", "kontakt")]
        if any(parts):
            out.append((title, ", ".join(x for x in parts if x)))
    return out + [(t, data[k]) for t, k in _PUBLIC if data.get(k)]


def blocks(products) -> list[list[tuple[str, str]]]:
    """Verschiedene Angaben der Varianten, jede nur einmal."""
    out = []
    for p in products:
        block = lines(p.compliance)
        if block and block not in out:
            out.append(block)
    return out


def as_html(data: dict) -> str:
    return "".join(f"<p><strong>{html.escape(t)}:</strong> {html.escape(v)}</p>" for t, v in lines(data))


def save(s, p: Product, form: dict, whole_brand: bool) -> int:
    data = {k: str(form.get(k) or "").strip()[:500] for k, _ in FIELDS}
    targets = [p]
    if whole_brand and p.brand:
        targets = s.scalars(select(Product).where(Product.company_id == p.company_id, Product.brand == p.brand)).all()
    for t in targets:
        new = dict(t.compliance or {})
        for k, v in data.items():
            # beim Übertragen auf die Marke nichts mit Leerem überschreiben
            if v or t.id == p.id:
                new[k] = v
        t.compliance = {k: v for k, v in new.items() if v}
    s.commit()
    return len(targets)


def missing(p: Product) -> bool:
    return any(not (p.compliance or {}).get(k) for k in REQUIRED)


def as_csv(products) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["SKU", "EAN", "Artikel", "Marke"] + [title for _, title in FIELDS])
    for p in products:
        row = [p.sku, p.ean, p.name, p.brand] + [(p.compliance or {}).get(k, "") for k, _ in FIELDS]
        # Excel soll nichts als Formel ausführen
        w.writerow(["'" + v if v and v[:1] in "=+-@" else v for v in row])
    return "\ufeff" + buf.getvalue()
