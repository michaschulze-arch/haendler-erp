"""Inhalte (Titel, Bullet Points, Beschreibung, Keywords, Bilder, Bildbeschreibungen) aller Kanäle.

Ablauf: Abrufen -> Entwurf bearbeiten (oder Stamm-Inhalt übernehmen) -> Prüfen -> nach
Bestätigung übertragen. Ohne Bestätigung wird nie etwas beim Kanal geändert.
"""
import copy
from datetime import datetime

from sqlalchemy import select

from . import produktdaten
from .config import Config
from .connectors import CONNECTORS, get_connector
from .models import Company, Listing, Product

EMPTY = {"title": "", "bullets": [], "description": "", "keywords": "", "seo_title": "",
         "seo_description": "", "images": []}


class ContentError(Exception):
    pass


def _account(cfg: Config, key: str):
    acc = next((a for a in cfg.accounts if a.key == key), None)
    if not acc:
        raise ContentError(f"Konto {key} nicht in config.yaml")
    return acc


def pull(cfg: Config, s, account_key: str) -> str:
    acc = _account(cfg, account_key)
    if "listings_read" not in CONNECTORS[acc.channel].capabilities():
        raise ContentError(f"{acc.name}: Inhalte abrufen ist für {acc.channel} noch nicht eingebaut")
    company = s.scalar(select(Company).where(Company.key == acc.company))
    known = list(s.scalars(select(Product.sku).where(Product.company_id == company.id)).all())
    items = get_connector(acc.channel, acc.credentials).fetch_listings(known)
    now = datetime.utcnow()
    new = 0
    for n in items:
        row = s.scalar(select(Listing).where(Listing.account_key == acc.key,
                                             Listing.external_id == n.external_id))
        if row is None:
            row = Listing(company_id=company.id, account_key=acc.key, channel=acc.channel,
                          external_id=n.external_id)
            s.add(row)
            new += 1
        row.sku, row.skus, row.product_type, row.asin = n.sku, n.skus or [n.sku], n.product_type, n.asin
        row.status, row.price, row.raw = n.status, n.price, n.raw
        row.live = {**EMPTY, **n.content}
        row.last_pulled, row.last_error = now, None
    s.commit()
    return f"{acc.name}: {len(items)} Angebote abgerufen, {new} neu"


def check(cfg: Config, listing: Listing, content: dict) -> list[str]:
    """Lokale Prüfung gegen die Grenzen des Kanals."""
    cls = CONNECTORS.get(listing.channel)
    lim = cls.limits if cls else {}
    msgs = []
    if not content.get("title"):
        msgs.append("Titel fehlt")
    if lim.get("title") and len(content.get("title", "")) > lim["title"]:
        msgs.append(f"Titel ist {len(content['title'])} Zeichen lang (max. {lim['title']})")
    bullets = [b for b in content.get("bullets", []) if b]
    if lim.get("bullets") and len(bullets) > lim["bullets"]:
        msgs.append(f"{len(bullets)} Bullet Points (max. {lim['bullets']})")
    for i, b in enumerate(bullets, 1):
        if lim.get("bullet") and len(b) > lim["bullet"]:
            msgs.append(f"Bullet Point {i} ist {len(b)} Zeichen lang (max. {lim['bullet']})")
    for f in ("description", "seo_title", "seo_description"):
        if lim.get(f) and len(content.get(f, "")) > lim[f]:
            msgs.append(f"{f} ist {len(content[f])} Zeichen lang (max. {lim[f]})")
    if lim.get("keywords") and len(content.get("keywords", "").encode()) > lim["keywords"]:
        msgs.append(f"Keywords sind {len(content['keywords'].encode())} Bytes lang (max. {lim['keywords']})")
    for img in content.get("images", []):
        if img.get("url") and not img["url"].startswith("https://"):
            msgs.append(f"Bild-URL muss mit https:// beginnen: {img['url'][:60]}")
    if cls and cls.image_alt:
        missing = sum(1 for i in content.get("images", []) if i.get("url") and not i.get("alt"))
        if missing:
            msgs.append(f"Hinweis: {missing} Bild(er) ohne Bildbeschreibung (wichtig für SEO und Barrierefreiheit)")
    return msgs


def save_draft(s, listing_id: int, content: dict):
    row = s.get(Listing, listing_id)
    row.draft = {**EMPTY, **(row.live or {}), **content}
    if row.draft == {**EMPTY, **(row.live or {})}:
        row.draft = None  # nichts geändert
    s.commit()


def discard_draft(s, listing_id: int):
    row = s.get(Listing, listing_id)
    row.draft, row.issues = None, []
    s.commit()


def validate(cfg: Config, s, listing_id: int) -> list[str]:
    row = s.get(Listing, listing_id)
    if not row.draft:
        raise ContentError("Kein Entwurf vorhanden")
    local = check(cfg, row, row.draft)
    blocking = [m for m in local if not m.startswith("Hinweis")]
    if blocking:
        row.issues = local
        s.commit()
        return local
    acc = _account(cfg, row.account_key)
    try:
        remote = get_connector(acc.channel, acc.credentials).push_listing(row, row.draft, validate_only=True)
    except Exception as e:
        remote = [f"FEHLER: {e}"]
    row.issues = local + remote
    s.commit()
    return row.issues


def push(cfg: Config, s, listing_id: int, confirmed: bool) -> list[str]:
    if not confirmed:
        raise ContentError("Bitte bestätigen Sie die Übertragung")
    row = s.get(Listing, listing_id)
    if not row.draft:
        raise ContentError("Kein Entwurf vorhanden")
    blocking = [m for m in check(cfg, row, row.draft) if not m.startswith("Hinweis")]
    if blocking:
        raise ContentError(" | ".join(blocking))
    acc = _account(cfg, row.account_key)
    try:
        msgs = get_connector(acc.channel, acc.credentials).push_listing(row, row.draft)
    except Exception as e:
        row.last_error = str(e)[:2000]
        s.commit()
        raise
    row.live, row.draft = copy.deepcopy(row.draft), None
    row.issues, row.last_pushed, row.last_error = msgs, datetime.utcnow(), None
    s.commit()
    return msgs


def listings_for_product(s, product: Product) -> list[Listing]:
    rows = s.scalars(select(Listing).where(Listing.company_id == product.company_id)).all()
    return [r for r in rows if product.sku == r.sku or product.sku in (r.skus or [])]


def apply_master(s, product_id: int) -> int:
    """Stamm-Inhalt des Artikels als Entwurf in alle verknüpften Angebote übernehmen.
    Es werden nur Felder übernommen, die der jeweilige Kanal unterstützt und die im Stamm gefüllt sind."""
    p = s.get(Product, product_id)
    master = p.content or {}
    n = 0
    for row in listings_for_product(s, p):
        cls = CONNECTORS.get(row.channel)
        fields = cls.content_fields if cls else set()
        base = {**EMPTY, **(row.draft or row.live or {})}
        for f in fields:
            val = master.get(f)
            if f == "images" and val:
                if not cls.image_alt:
                    val = [{"url": i["url"], "alt": "", "id": ""} for i in val]
                # vorhandene Bild-IDs behalten, damit nur Alt-Texte geändert statt Bilder neu hochgeladen werden
                ids = {i["url"]: i.get("id", "") for i in (row.live or {}).get("images", [])}
                val = [{**i, "id": ids.get(i["url"], "")} for i in val]
            if val:
                base[f] = val
        block = produktdaten.as_html(p.compliance)
        if block and "description" in fields and block not in (base.get("description") or ""):
            base["description"] = (base.get("description") or "") + block  # Pflichtangaben mit übergeben
        save_draft(s, row.id, base)
        n += 1
    return n


def import_to_products(s, listing_id: int, save_image) -> str:
    """Angebot (z. B. aus Shopify) in die eigenen Artikel übernehmen – für den eigenen Shop.
    Bilder werden auf den eigenen Server geladen, damit sie nach einer Kündigung erhalten bleiben."""
    import httpx

    row = s.get(Listing, listing_id)
    live = {**EMPTY, **(row.live or {})}
    variants = (row.raw or {}).get("variants", {}).get("nodes") if isinstance(row.raw, dict) else None
    if not variants:
        variants = [{"sku": sku, "price": row.price, "title": ""} for sku in (row.skus or [row.sku]) if sku]
    variants = [v for v in variants if v.get("sku")]
    if not variants:
        raise ContentError("Angebot hat keine SKU – bitte im Kanal eine Artikelnummer vergeben")
    images = []
    with httpx.Client(timeout=30, follow_redirects=True) as c:
        for img in live.get("images", []):
            try:
                r = c.get(img["url"])
                r.raise_for_status()
                name = img["url"].split("?")[0].rsplit("/", 1)[-1] or "bild.jpg"
                images.append({"url": save_image(r.content, name), "alt": img.get("alt", ""), "id": ""})
            except Exception:
                images.append({"url": img["url"], "alt": img.get("alt", ""), "id": ""})
    content = {k: live.get(k) for k in ("title", "bullets", "description", "keywords", "seo_title", "seo_description")}
    content["images"] = images
    parent = variants[0]["sku"] if len(variants) > 1 else ""
    handle = (row.raw or {}).get("handle", "") if isinstance(row.raw, dict) else ""
    created = 0
    for v in variants:
        p = s.scalar(select(Product).where(Product.company_id == row.company_id, Product.sku == v["sku"]))
        if p is None:
            p = Product(company_id=row.company_id, sku=v["sku"])
            s.add(p)
            created += 1
        p.name = live.get("title") or p.name
        p.price = float(v.get("price") or row.price or 0)
        p.parent_sku = parent
        label = v.get("title") or ""
        p.variant_label = "" if label in ("Default Title", live.get("title")) else label
        p.group = p.group or row.product_type
        p.content = content
        p.shop_visible = True
        if handle and (v["sku"] == (parent or v["sku"])):
            p.slug = handle
    s.commit()
    return (f"{len(variants)} Variante(n) in den eigenen Shop übernommen ({created} neu), "
            f"{sum(1 for i in images if i['url'].startswith('/media/'))} Bild(er) gesichert")
