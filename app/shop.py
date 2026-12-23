"""Eigener Shop (Baukasten).

Ein Shop gehört zu einer Firma und ist zugleich ein Verkaufskonto: Bestellungen landen direkt
in der Bestellliste und laufen wie alle anderen durch Versand, Rechnung, Bestand und Buchhaltung.

Erreichbar unter der eigenen Domain (config.yaml → shops → domain) oder zur Vorschau unter
/shop/<key>/. Bestellen ist erst möglich, wenn alle Pflichttexte eingetragen sind.
"""
import hashlib
import logging
import re
import secrets
import unicodedata
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from urllib.parse import quote_plus
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from . import mailer
from .config import Config, ShopConfig
from .db import SessionLocal
from .lager import RESERVED
from . import produktdaten
from .models import Company, Order, OrderItem, Product, ShopPage
from .payments import PROVIDERS, get_provider

log = logging.getLogger("shop")
router = APIRouter()
LEGAL = [("impressum", "Impressum"), ("agb", "AGB"), ("datenschutz", "Datenschutz"),
         ("widerruf", "Widerrufsbelehrung"), ("versand-zahlung", "Versand & Zahlung")]
REQUIRED = {"impressum", "agb", "datenschutz", "widerruf"}
CART_COOKIE = "warenkorb"

_cfg: Config | None = None
_templates = None
MEDIA_DIR: Path | None = None
ATTR = ("", "")


def setup(cfg: Config, templates, media_dir: Path, attribution: tuple[str, str]):
    global _cfg, _templates, MEDIA_DIR, ATTR
    _cfg, _templates, MEDIA_DIR, ATTR = cfg, templates, media_dir, attribution


# ---------------------------------------------------------------- Hilfen

def slugify(text: str) -> str:
    t = text.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:80] or "artikel"


def shop_by_key(key: str) -> ShopConfig:
    sh = next((x for x in _cfg.shops if x.key == key), None)
    if not sh:
        raise HTTPException(404)
    return sh


def shop_for_host(host: str) -> ShopConfig | None:
    host = (host or "").split(":")[0].lower()
    return next((x for x in _cfg.shops if x.domain and host in (x.domain.lower(), "www." + x.domain.lower())), None)


def base_url(request: Request, sh: ShopConfig) -> str:
    return "" if request.scope.get("shop_host") else f"/shop/{sh.key}"


def money(x) -> str:
    return f"{Decimal(str(x)):,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def D(x) -> Decimal:
    return Decimal(str(x or 0)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _serializer():
    return URLSafeSerializer(_cfg.secret, salt="warenkorb")


def read_cart(request: Request, sh: ShopConfig) -> dict[str, int]:
    raw = request.cookies.get(f"{CART_COOKIE}_{sh.key}")
    if not raw:
        return {}
    try:
        data = _serializer().loads(raw)
        return {str(k): max(0, min(int(v), 99)) for k, v in data.items() if int(v) > 0}
    except (BadSignature, ValueError, AttributeError):
        return {}


def write_cart(resp: Response, sh: ShopConfig, cart: dict):
    resp.set_cookie(f"{CART_COOKIE}_{sh.key}", _serializer().dumps(cart), max_age=60 * 60 * 24 * 30,
                    httponly=True, samesite="lax")


def pages(s, sh: ShopConfig) -> dict[str, ShopPage]:
    return {p.slug: p for p in s.scalars(select(ShopPage).where(ShopPage.shop_key == sh.key)).all()}


def missing_legal(s, sh: ShopConfig) -> list[str]:
    pg = pages(s, sh)
    def ok(p):
        return p and p.body.strip() and "HIER DEN TEXT EINFÜGEN" not in p.body
    return [title for slug, title in LEGAL if slug in REQUIRED and not ok(pg.get(slug))]


def visible_products(s, sh: ShopConfig) -> list[Product]:
    company = s.scalar(select(Company).where(Company.key == sh.company))
    return s.scalars(select(Product).where(Product.company_id == company.id, Product.shop_visible.is_(True),
                                           Product.price > 0).order_by(Product.parent_sku, Product.sku)).all()


def reserved(s, company_id: int) -> dict[str, int]:
    rows = s.execute(select(OrderItem.sku, func.sum(OrderItem.quantity)).join(Order)
                     .where(Order.company_id == company_id, Order.status.in_(RESERVED))
                     .group_by(OrderItem.sku)).all()
    return {sku: int(n or 0) for sku, n in rows}


def group_products(products: list[Product], res: dict) -> list[dict]:
    """Varianten (gleiche parent_sku) zu einem Shop-Produkt zusammenfassen."""
    groups: dict[str, dict] = {}
    for p in products:
        key = p.parent_sku or p.sku
        g = groups.setdefault(key, {"key": key, "variants": [], "main": None})
        g["variants"].append(p)
        if p.sku == key or g["main"] is None or (p.content and p.content.get("title") and not (g["main"].content or {}).get("title")):
            g["main"] = p if (p.sku == key or g["main"] is None) else g["main"]
    out = []
    for g in groups.values():
        m = g["main"]
        c = m.content or {}
        title = c.get("title") or m.name or m.sku
        images = c.get("images") or next(((v.content or {}).get("images") for v in g["variants"]
                                          if (v.content or {}).get("images")), []) or []
        for v in g["variants"]:
            v._available = None if not v.sync_stock else v.stock - res.get(v.sku, 0)
        def size_key(label):  # Größen numerisch sortieren (36-38 vor 39-41 ...)
            nums = [int(x) for x in re.findall(r"\d+", label)]
            return (re.sub(r"[\d\-/ ]+", "", label), nums)
        g["variants"].sort(key=lambda v: size_key(v.variant_label or v.sku))
        parts = [v.variant_label.split(" / ") for v in g["variants"] if v.variant_label]
        option_count = len(parts[0]) if parts and all(len(x) == len(parts[0]) for x in parts) else 1
        option_values = []
        if option_count > 1:
            for i in range(option_count):
                vals = []
                for x in parts:
                    if x[i] not in vals:
                        vals.append(x[i])
                option_values.append(sorted(vals, key=lambda t: ([int(n) for n in re.findall(r"\d+", t)] or [999], t)))
        prices = [float(v.price) for v in g["variants"]]
        colors, sizes = set(), set()
        for v in g["variants"]:
            for part in (v.variant_label or "").split(" / "):
                part = part.strip()
                if not part:
                    continue
                (sizes if re.search(r"\d", part) else colors).add(part)
        text_all = " ".join([m.name or "", (c.get("title") or ""), m.group or "", c.get("keywords") or "",
                             re.sub(r"<[^>]+>", " ", c.get("description") or "")]).lower()
        pm = re.search(r"\b(\d+)\s*(?:paar|er-?pack)", f"{m.name} {title}", re.I)
        out.append({"colors": colors, "sizes": sizes, "text": text_all, "key": g["key"], "brand": m.brand or "",
                    "pairs": int(pm.group(1)) if pm else 1, "slug": m.slug or slugify(title), "title": title, "main": m,
                    "variants": g["variants"], "images": images, "price_from": min(prices),
                    "price_varies": len(set(prices)) > 1, "group": m.group, "option_values": option_values,
                    "variant_map": {v.variant_label: {"sku": v.sku, "price": money(v.price), "price_num": float(v.price),
                                                      "available": v._available is None or v._available > 0}
                                    for v in g["variants"]},
                    "bullets": c.get("bullets") or [], "description": c.get("description") or "",
                    "pflicht": produktdaten.blocks(g["variants"]),
                    "seo_title": c.get("seo_title") or title, "seo_description": c.get("seo_description") or "",
                    "soldout": all(v._available is not None and v._available <= 0 for v in g["variants"])})
    return out


def packs_for(sh: ShopConfig, p: Product) -> list[tuple[int, int]]:
    """Pack-Größen für einen Artikel: [(Anzahl, Rabatt %)]. Artikel, die selbst schon ein Mehrfachpack sind, nur einzeln."""
    if re.search(r"\b\d+\s*(paar\b|er\b|er-?pack|er-?set|er-?vorrat|-?pack\b)", f"{p.name} {(p.content or {}).get('title', '')}", re.I):
        return [(1, 0)]
    out = sorted((int(n), int(d)) for n, d in (sh.packs or {"1": 0}).items())
    return out if out and out[0][0] == 1 else [(1, 0)] + out


def _int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def pack_unit_price(price, discount: int) -> Decimal:
    return D(Decimal(str(price)) * (100 - discount) / 100)


def shipping_cost(sh: ShopConfig, country: str, subtotal: Decimal) -> Decimal | None:
    rule = sh.shipping.get(country.upper())
    if rule is None:
        return None
    if rule.get("free_from") is not None and subtotal >= D(rule["free_from"]):
        return Decimal("0.00")
    return D(rule.get("cost", 0))


def cart_lines(s, sh: ShopConfig, cart: dict) -> tuple[list[dict], Decimal]:
    products = {p.sku: p for p in visible_products(s, sh)}
    lines, subtotal = [], Decimal("0")
    for cart_key, qty in cart.items():
        sku, _, n = cart_key.partition("|")
        p = products.get(sku)
        if not p or qty <= 0:
            continue
        packs = dict(packs_for(sh, p))
        n = int(n or 1)
        if n not in packs:
            continue
        unit = pack_unit_price(p.price, packs[n])  # Preis je Paar
        total = unit * n * qty
        subtotal += total
        c = p.content or {}
        feats = [b for b in (c.get("bullets") or []) if b][:2]
        if not feats and c.get("description"):  # wesentliche Merkmale aus der Beschreibung
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c["description"])).strip()
            m = re.search(r"Material:[^.·]{3,80}", text)
            feats = [m.group(0).strip()] if m else [text[:140] + ("…" if len(text) > 140 else "")]
        lines.append({"p": p, "qty": qty, "total": total, "features": feats, "pack": n, "unit": unit,
                      "key": cart_key, "pack_price": unit * n,
                      "title": ((p.content or {}).get("title") or p.name or p.sku)
                      + (f" – {p.variant_label}" if p.variant_label else "")
                      + (f" – {n}er-Pack" if n > 1 else ""),
                      "image": ((p.content or {}).get("images") or [{}])[0].get("url", "")})
    return lines, subtotal


def render(request, sh: ShopConfig, name: str, **ctx):
    with SessionLocal() as s:
        pg = pages(s, sh)
        groups = sorted({p.group for p in visible_products(s, sh) if p.group})
    if sh.groups_menu:
        groups = [g for g in sh.groups_menu if g in groups]
    from .security import clean_html
    ctx.update(sh=sh, base=base_url(request, sh), money=money, clean_html=clean_html, legal=LEGAL, pages=pg, menu=groups,
               cart_count=sum(read_cart(request, sh).values()), attribution_url=ATTR[0],
               attribution_text=ATTR[1], slugify=slugify, idx=shop_index(sh))
    return _templates.TemplateResponse(request, f"shop/{name}", ctx)


# ---------------------------------------------------------------- Seiten

def _size_key(t):
    nums = [int(n) for n in re.findall(r"\d+", t)]
    return (nums or [999], t)


def _filtered(request, items):
    q = (request.query_params.get("q") or "").strip().lower()
    farbe = request.query_params.get("farbe") or ""
    groesse = request.query_params.get("groesse") or ""
    kat = request.query_params.get("kategorie") or ""
    marke = request.query_params.get("marke") or ""
    paar = request.query_params.get("paar") or ""
    res = []
    for i in items:
        if marke and slugify(i["brand"]) != marke:
            continue
        if paar and str(i["pairs"]) != paar:
            continue
        if q and not all(w in i["text"] for w in q.split()):
            continue
        if kat and slugify(i["group"] or "") != kat:
            continue
        if farbe or groesse:  # nur Produkte, die genau diese Kombination verfügbar haben
            ok = False
            for v in i["variants"]:
                parts = [p.strip() for p in (v.variant_label or "").split(" / ")]
                if (not farbe or farbe in parts) and (not groesse or groesse in parts) \
                        and (v._available is None or v._available > 0):
                    ok = True
                    break
            if not ok:
                continue
        res.append(i)
    facets = {"farben": sorted({c for i in items for c in i["colors"]}),
              "groessen": sorted({z for i in items for z in i["sizes"]}, key=_size_key),
              "kategorien": sorted({i["group"] for i in items if i["group"]}),
              "marken": sorted({i["brand"] for i in items if i["brand"]}),
              "paare": sorted({i["pairs"] for i in items})}
    active = {"q": request.query_params.get("q") or "", "farbe": farbe, "groesse": groesse, "kategorie": kat,
              "marke": marke, "paar": paar}
    return res, facets, active


@router.get("/shop/{key}/", response_class=HTMLResponse)
def home(request: Request, key: str):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        company = s.scalar(select(Company).where(Company.key == sh.company))
        all_items = group_products(visible_products(s, sh), reserved(s, company.id))
        start = pages(s, sh).get("start")
    items, facets, active = _filtered(request, all_items)
    filtering = any(active.values())
    return render(request, sh, "home.html", items=items, start=None if filtering else start, title=sh.name,
                  heading=("Suchergebnisse" if filtering else None), facets=facets, active=active,
                  noindex=filtering)


def link_terms(html: str, base: str, current: str, items: list) -> str:
    """Erste Erwähnung anderer Kategorien und Marken im Text automatisch verlinken (nur außerhalb von Tags/Links)."""
    if not html:
        return html
    targets = {}
    for i in items:
        if i["group"] and i["group"] != current:
            targets[i["group"]] = f"{base}/kategorie/{slugify(i['group'])}"
        if i["brand"] and i["brand"] != current:
            targets[i["brand"].replace("®", "")] = f"{base}/marke/{slugify(i['brand'])}"
    parts = re.split(r"(<a\b.*?</a>|<[^>]+>)", html, flags=re.S | re.I)
    done = set()
    for term in sorted(targets, key=len, reverse=True):
        pat = re.compile(r"(?<![\w-])(" + re.escape(term) + r")(?![\w-])")
        for n, part in enumerate(parts):
            if term in done or part.startswith("<"):
                continue
            new, k = pat.subn(lambda m: f'<a href="{targets[term]}">{m.group(1)}</a>', part, count=1)
            if k:
                parts[n] = new
                done.add(term)
                parts = re.split(r"(<a\b.*?</a>|<[^>]+>)", "".join(parts), flags=re.S | re.I)
                break
    return "".join(parts)


def seo_text(sh, kind: str, slug: str):
    """Eigener Text für eine Kategorie- oder Markenseite (im Admin pflegbar): title = Einleitung, body = Text unten."""
    with SessionLocal() as s:
        pg = s.get(ShopPage, (sh.key, f"{kind}-{slug}"))
        return {"intro": pg.title, "body": pg.body} if pg and (pg.title or pg.body) else None


def _landing(request, key: str, heading: str, intro: str, pick, preset: dict, text=None):
    """Eigene, von Google auffindbare Seite je Marke, Größe und Stückzahl."""
    sh = shop_by_key(key)
    with SessionLocal() as s:
        company = s.scalar(select(Company).where(Company.key == sh.company))
        all_items = group_products(visible_products(s, sh), reserved(s, company.id))
    sel = [i for i in all_items if pick(i)]
    if not sel:
        raise HTTPException(404)
    items, facets, active = _filtered(request, sel)
    for k, v in preset.items():
        active[k] = active[k] or v
    filtering = any(request.query_params.get(k) for k in ("q", "farbe", "groesse", "marke", "paar", "kategorie"))
    intro = (text or {}).get("intro") or intro
    b = base_url(request, sh)
    crumbs = [("Startseite", f"{b}/"), (heading, "")]
    rel_cats = sorted({i["group"] for i in sel if i["group"]})
    return render(request, sh, "home.html", items=items, start=None, title=f"{heading} – {sh.name}", heading=heading,
                  intro=intro, seo_body=link_terms((text or {}).get("body", ""), b, heading, all_items), crumbs=crumbs,
                  rel_cats=rel_cats, facets=facets, active=active, noindex=filtering,
                  description=intro[:160],
                  canonical=str(request.url).split("?")[0])


@router.get("/shop/{key}/marke/{marke}", response_class=HTMLResponse)
def brand_page(request: Request, key: str, marke: str):
    name = next((b for b in _all_values(key, "brand") if slugify(b) == marke), None)
    if not name:
        raise HTTPException(404)
    return _landing(request, key, f"{name} Socken", f"Alle Socken und Strümpfe von {name} – nach Größe, Farbe und Packgröße filtern.",
                    lambda i: i["brand"] == name, {}, seo_text(shop_by_key(key), "marke", marke))


@router.get("/shop/{key}/groesse/{groesse}", response_class=HTMLResponse)
def size_page(request: Request, key: str, groesse: str):
    return _landing(request, key, f"Socken in Größe {groesse}",
                    f"Socken und Strümpfe in Größe {groesse} für Damen, Herren und Kinder – alle Modelle, die es in {groesse} gibt.",
                    lambda i: groesse in i["sizes"], {"groesse": groesse})


@router.get("/shop/{key}/paar/{n}", response_class=HTMLResponse)
def pairs_page(request: Request, key: str, n: int):
    head = "Socken einzeln – 1 Paar" if n == 1 else f"Socken im {n}er-Pack – {n} Paar"
    return _landing(request, key, head, f"{head}: alle Modelle, Farben und Größen auf einen Blick.",
                    lambda i: i["pairs"] == n, {})


def _all_values(key: str, field: str) -> list:
    sh = shop_by_key(key)
    with SessionLocal() as s:
        return sorted({getattr(p, field) for p in visible_products(s, sh) if getattr(p, field)})


def shop_index(sh: ShopConfig) -> dict:
    """Marken, Größen und Stückzahlen für Menü, Fußzeile und Sitemap."""
    with SessionLocal() as s:
        items = group_products(visible_products(s, sh), {})
    return {"marken": sorted({i["brand"] for i in items if i["brand"]}),
            "groessen": sorted({z for i in items for z in i["sizes"]}, key=_size_key),
            "paare": sorted({i["pairs"] for i in items})}


@router.get("/shop/{key}/kategorie/{group}", response_class=HTMLResponse)
def category(request: Request, key: str, group: str):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        company = s.scalar(select(Company).where(Company.key == sh.company))
        all_items = group_products(visible_products(s, sh), reserved(s, company.id))
    cat_items = [i for i in all_items if slugify(i["group"] or "") == group]
    if not cat_items:
        raise HTTPException(404)
    items, facets, active = _filtered(request, cat_items)
    active["kategorie"] = group
    name = cat_items[0]["group"]
    filtering = any(request.query_params.get(k) for k in ("q", "farbe", "groesse", "marke", "paar"))
    txt = seo_text(sh, "kategorie", group) or {}
    brands = {i["brand"] for i in cat_items}
    rel_cats = sorted({i["group"] for i in all_items if i["group"] and i["group"] != name and i["brand"] in brands})
    return render(request, sh, "home.html", items=items, start=None, title=f"{name} – {sh.name}", heading=name,
                  intro=txt.get("intro") or f"{name} in allen Größen und Farben – einzeln oder im Vorteilspack.",
                  seo_body=link_terms(txt.get("body", ""), base_url(request, sh), name, all_items),
                  rel_cats=rel_cats, crumbs=[("Startseite", f"{base_url(request, sh)}/"), (name, "")], facets=facets, active=active,
                  heading_is_cat=True, noindex=filtering, description=f"{name} kaufen bei {sh.name}: alle Größen, Farben und Packgrößen.",
                  canonical=str(request.url).split("?")[0])


@router.get("/shop/{key}/p/{slug}", response_class=HTMLResponse)
def product(request: Request, key: str, slug: str):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        company = s.scalar(select(Company).where(Company.key == sh.company))
        all_items = group_products(visible_products(s, sh), reserved(s, company.id))
        item = next((i for i in all_items if i["slug"] == slug), None)
    if not item:  # umbenannte Produkte: alte Adresse dauerhaft weiterleiten
        moved = next((i for i in all_items if slug in ((i["main"].content or {}).get("old_slugs") or [])), None)
        if moved:
            q = ("?" + request.url.query) if request.url.query else ""
            return RedirectResponse(f"{base_url(request, sh)}/p/{moved['slug']}{q}", 301)
        raise HTTPException(404)
    host = f"{request.url.scheme}://{request.url.netloc}"
    jsonld = {"@context": "https://schema.org", "@type": "Product", "name": item["title"], "sku": item["key"],
              "image": [host + i["url"] if i["url"].startswith("/") else i["url"] for i in item["images"]],
              "description": re.sub(r"<[^>]+>", " ", item["seo_description"] or item["description"])[:500].strip(),
              "brand": {"@type": "Brand", "name": item["main"].brand or sh.name},
              "offers": {"@type": "AggregateOffer", "priceCurrency": "EUR", "lowPrice": item["price_from"],
                         "offerCount": len(item["variants"]),
                         "availability": "https://schema.org/OutOfStock" if item["soldout"] else "https://schema.org/InStock"}}
    # Interne Verlinkung: Brotkrumen, andere Packgrößen, ähnliche Produkte, Marke/Kategorie/Größen
    base = base_url(request, sh)
    host_base = f"{host}{base}"
    crumbs = [("Startseite", f"{base}/")]
    if item["group"]:
        crumbs.append((item["group"], f"{base}/kategorie/{slugify(item['group'])}"))
    crumbs.append((item["title"], ""))
    jsonld_bc = {"@context": "https://schema.org", "@type": "BreadcrumbList",
                 "itemListElement": [{"@type": "ListItem", "position": n, "name": t,
                                      **({"item": host + u if u.startswith("/") else u} if u else {})}
                                     for n, (t, u) in enumerate(crumbs, 1)]}
    same_group = [i for i in all_items if i["key"] != item["key"] and i["group"] == item["group"] and item["group"]]
    other_packs = sorted([i for i in same_group if i["brand"] == item["brand"] and i["pairs"] != item["pairs"]],
                         key=lambda i: i["pairs"])
    related = [i for i in same_group if i not in other_packs][:4]
    if len(related) < 4:  # mit Produkten derselben Marke auffüllen
        related += [i for i in all_items if i["key"] != item["key"] and i["brand"] == item["brand"]
                    and i not in related and i not in other_packs][:4 - len(related)]
    packs = packs_for(sh, item["main"])
    pre = {"farbe": request.query_params.get("farbe", ""), "groesse": request.query_params.get("groesse", "")}
    return render(request, sh, "product.html", item=item, jsonld=jsonld, title=item["seo_title"]
                  if sh.name.lower() in item["seo_title"].lower() else f"{item['seo_title']} – {sh.name}",
                  description=(item["seo_description"] or jsonld["description"])[:160], packs=packs, pre=pre,
                  crumbs=crumbs, jsonld_bc=jsonld_bc, other_packs=other_packs, related=related, host_base=host_base)


@router.get("/shop/{key}/products/{handle}")
def shopify_redirect(request: Request, key: str, handle: str):
    """Alte Shopify-Adressen dauerhaft weiterleiten – Google-Platzierungen bleiben erhalten."""
    sh = shop_by_key(key)
    return RedirectResponse(f"{base_url(request, sh)}/p/{handle}", 301)


@router.get("/shop/{key}/collections/{rest:path}")
def shopify_collection_redirect(request: Request, key: str, rest: str):
    sh = shop_by_key(key)
    return RedirectResponse(f"{base_url(request, sh)}/", 301)


@router.get("/shop/{key}/seite/{slug}", response_class=HTMLResponse)
def page(request: Request, key: str, slug: str):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        pg = pages(s, sh).get(slug)
    title = pg.title if pg and pg.title else dict(LEGAL).get(slug)
    if not title:
        raise HTTPException(404)
    return render(request, sh, "page.html", page=pg, page_title=title, title=f"{title} – {sh.name}")


@router.get("/shop/{key}/warenkorb", response_class=HTMLResponse)
def cart_view(request: Request, key: str, hinweis: str = ""):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        lines, subtotal = cart_lines(s, sh, read_cart(request, sh))
        blocked = missing_legal(s, sh)
    ship = shipping_cost(sh, "DE", subtotal) if "DE" in sh.shipping else None
    return render(request, sh, "cart.html", lines=lines, subtotal=subtotal, ship=ship, hinweis=hinweis,
                  blocked=blocked, title=f"Warenkorb – {sh.name}", noindex=True)


@router.post("/shop/{key}/warenkorb")
async def cart_update(request: Request, key: str):
    sh = shop_by_key(key)
    form = await request.form()
    cart = read_cart(request, sh)
    if form.get("sku"):
        n, qty = _int(form.get("pack"), 1), _int(form.get("qty"), 1)
        ck = f"{form['sku']}|{n}" if n > 1 else form["sku"]
        cart[ck] = min(cart.get(ck, 0) + max(qty, 1), 99)
    for k, v in form.items():
        if k.startswith("qty_"):
            cart[k[4:]] = max(0, min(_int(v, 0), 99))
    cart = {k: v for k, v in cart.items() if v > 0}
    resp = RedirectResponse(f"{base_url(request, sh)}/warenkorb", 303)
    write_cart(resp, sh, cart)
    return resp


@router.get("/shop/{key}/kasse", response_class=HTMLResponse)
def checkout_form(request: Request, key: str, fehler: str = ""):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        lines, subtotal = cart_lines(s, sh, read_cart(request, sh))
        blocked = missing_legal(s, sh)
    if not lines:
        return RedirectResponse(f"{base_url(request, sh)}/warenkorb", 303)
    providers = [(k, PROVIDERS[k]) for k in sh.payments if k in PROVIDERS]
    return render(request, sh, "checkout.html", lines=lines, subtotal=subtotal, providers=providers,
                  countries=list(sh.shipping), fehler=fehler, blocked=blocked, f={},
                  ship_rules=sh.shipping, title=f"Kasse – {sh.name}", noindex=True)


def _next_number(s, sh: ShopConfig) -> str:
    n = s.scalar(select(func.count()).select_from(Order).where(Order.account_key == sh.key)) or 0
    while True:
        n += 1
        num = f"{sh.order_prefix}{10000 + n}"
        if not s.scalar(select(Order.id).where(Order.account_key == sh.key, Order.external_id == num)):
            return num


@router.post("/shop/{key}/kasse", response_class=HTMLResponse)
async def checkout_place(request: Request, key: str):
    sh = shop_by_key(key)
    form = {k: (v.strip() if isinstance(v, str) else v) for k, v in (await request.form()).items()}
    base = base_url(request, sh)
    cart = read_cart(request, sh)

    def back(msg):
        providers = [(k, PROVIDERS[k]) for k in sh.payments if k in PROVIDERS]
        with SessionLocal() as s2:
            lines2, sub2 = cart_lines(s2, sh, cart)
        return render(request, sh, "checkout.html", lines=lines2, subtotal=sub2, providers=providers,
                      countries=list(sh.shipping), fehler=msg, blocked=[], f=form, ship_rules=sh.shipping,
                      title=f"Kasse – {sh.name}", noindex=True)

    if form.get("website"):  # Honeypot gegen Bots
        raise HTTPException(400)
    required = ["email", "vorname", "nachname", "strasse", "plz", "ort", "land", "zahlung"]
    if any(not form.get(f) for f in required):
        return back("Bitte alle Pflichtfelder ausfüllen.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", form["email"]):
        return back("Bitte eine gültige E-Mail-Adresse angeben.")
    if form.get("agb") != "ja":
        return back("Bitte bestätigen Sie, dass Sie die AGB und die Widerrufsbelehrung gelesen haben.")
    if form["zahlung"] not in sh.payments or form["zahlung"] not in PROVIDERS:
        return back("Bitte eine Zahlungsart wählen.")
    with SessionLocal() as s:
        if missing_legal(s, sh):
            return back("Der Shop ist noch nicht freigeschaltet.")
        lines, subtotal = cart_lines(s, sh, cart)
        if not lines:
            return RedirectResponse(f"{base}/warenkorb", 303)
        company = s.scalar(select(Company).where(Company.key == sh.company))
        res = reserved(s, company.id)
        need: dict[str, int] = {}
        for l in lines:
            need[l["p"].sku] = need.get(l["p"].sku, 0) + l["qty"] * l["pack"]
        for l in lines:
            p = l["p"]
            if p.sync_stock and p.stock - res.get(p.sku, 0) < need[p.sku]:
                return back(f"{l['title']}: leider nur noch {max(p.stock - res.get(p.sku, 0), 0)} Paar verfügbar.")
        ship = shipping_cost(sh, form["land"], subtotal)
        if ship is None:
            return back("In dieses Land liefern wir leider nicht.")
        name = f"{form['vorname']} {form['nachname']}"
        o = Order(company_id=company.id, account_key=sh.key, channel="shop", external_id=_next_number(s, sh),
                  order_date=datetime.utcnow(), channel_status="", status="zahlung_offen",
                  buyer_name=name, buyer_email=form["email"].lower(), ship_name=name,
                  ship_company=form.get("firma", "")[:200], ship_street=form["strasse"][:200],
                  ship_street2=form.get("zusatz", "")[:200], ship_zip=form["plz"][:20], ship_city=form["ort"][:100],
                  ship_country=form["land"].upper()[:2], ship_phone=form.get("telefon", "")[:50],
                  total=subtotal + ship, currency="EUR", payment_method=form["zahlung"],
                  raw={"shop": sh.key, "agb_bestaetigt": datetime.utcnow().isoformat(), "versand": str(ship),
                       "hinweis": form.get("hinweis", "")[:500]})
        for l in lines:
            o.items.append(OrderItem(sku=l["p"].sku, title=l["title"], quantity=l["qty"] * l["pack"], unit_price=l["unit"]))
        s.add(o)
        s.commit()
        token = _order_token(o.id)
        provider = get_provider(form["zahlung"], sh.payments[form["zahlung"]])
        host = f"{request.url.scheme}://{request.url.netloc}"
        try:
            result = provider.start(o, f"{host}{base}/bezahlt/{token}", f"{host}{base}/abgebrochen/{token}", sh.name)
        except Exception as e:
            log.error("Zahlung %s: %s", o.external_id, e)
            o.status, o.last_error = "storniert", f"Zahlung konnte nicht gestartet werden: {e}"[:1000]
            s.commit()
            return back("Die Zahlung konnte nicht gestartet werden. Bitte wählen Sie eine andere Zahlungsart.")
        o.payment_ref = result.reference
        s.commit()
        if result.redirect_url:
            resp = RedirectResponse(result.redirect_url, 303)
        else:  # z. B. Vorkasse
            _confirmation_mail(o.id)
            resp = RedirectResponse(f"{base}/danke/{token}", 303)
    write_cart(resp, sh, {})
    return resp


def _order_token(order_id: int) -> str:
    sig = hashlib.sha256(f"{_cfg.secret}:bestellung:{order_id}".encode()).hexdigest()[:16]
    return f"{order_id}-{sig}"


def _order_from_token(s, tok: str) -> Order | None:
    try:
        oid = int(tok.split("-")[0])
    except ValueError:
        return None
    if not secrets.compare_digest(_order_token(oid), tok):
        return None
    return s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == oid))


def mark_paid(order_id: int) -> bool:
    with SessionLocal() as s:
        o = s.get(Order, order_id)
        if o.status != "zahlung_offen":
            return False
        o.status, o.channel_status = "neu", f"bezahlt ({o.payment_method})"
        method = o.payment_method
        from .rules import apply_rules
        o_full = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
        todo = apply_rules(s, o_full, sh_company_key(o.account_key))
        s.commit()
    _confirmation_mail(order_id, payment_received=(method == "vorkasse"))
    if todo["rechnung"] or todo["mails"]:
        from .sync import run_followups
        run_followups(_cfg, [(o, todo)])
    return True


def sh_company_key(shop_key: str) -> str:
    sh = next((x for x in _cfg.shops if x.key == shop_key), None)
    return sh.company if sh else ""


@router.get("/shop/{key}/bezahlt/{tok}")
def payment_return(request: Request, key: str, tok: str):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        o = _order_from_token(s, tok)
        if not o:
            raise HTTPException(404)
        oid, status, method = o.id, o.status, o.payment_method
        paid = False
        if status == "zahlung_offen":
            try:
                paid = get_provider(method, sh.payments[method]).confirm(o, dict(request.query_params))
            except Exception as e:
                log.error("Zahlungsbestätigung %s: %s", o.external_id, e)
    if paid:
        mark_paid(oid)
    return RedirectResponse(f"{base_url(request, sh)}/danke/{tok}", 303)


@router.get("/shop/{key}/abgebrochen/{tok}", response_class=HTMLResponse)
def payment_cancel(request: Request, key: str, tok: str):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        o = _order_from_token(s, tok)
        if not o:
            raise HTTPException(404)
        if o.status == "zahlung_offen":
            o.status, o.last_error = "storniert", "Zahlung vom Kunden abgebrochen"
            s.commit()
    return render(request, sh, "page.html", page=None, page_title="Zahlung abgebrochen",
                  text="Die Zahlung wurde abgebrochen. Ihre Bestellung wurde nicht ausgeführt. "
                       "Sie können es gern erneut versuchen.", title=sh.name, noindex=True)


@router.get("/shop/{key}/danke/{tok}", response_class=HTMLResponse)
def thanks(request: Request, key: str, tok: str):
    sh = shop_by_key(key)
    with SessionLocal() as s:
        o = _order_from_token(s, tok)
        if not o:
            raise HTTPException(404)
        bank = get_provider("vorkasse", sh.payments["vorkasse"]).bank_text(o) \
            if o.payment_method == "vorkasse" and "vorkasse" in sh.payments else ""
    return render(request, sh, "thanks.html", o=o, bank=bank, title=f"Vielen Dank – {sh.name}", noindex=True)


@router.get("/shop/{key}/sitemap.xml")
def sitemap(request: Request, key: str):
    sh = shop_by_key(key)
    host = f"{request.url.scheme}://{request.url.netloc}{base_url(request, sh)}"
    with SessionLocal() as s:
        items = group_products(visible_products(s, sh), {})
    urls = [f"{host}/"] + [f"{host}/p/{i['slug']}" for i in items] \
        + [f"{host}/kategorie/{slugify(g)}" for g in sorted({i['group'] for i in items if i['group']})] \
        + [f"{host}/marke/{slugify(b)}" for b in sorted({i['brand'] for i in items if i['brand']})] \
        + [f"{host}/groesse/{z}" for z in sorted({z for i in items for z in i['sizes']}, key=_size_key)] \
        + [f"{host}/paar/{n}" for n in sorted({i['pairs'] for i in items})] \
        + [f"{host}/seite/{slug}" for slug, _ in LEGAL]
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' \
        + "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls) + "</urlset>\n"
    return Response(xml, media_type="application/xml")


@router.get("/shop/{key}/robots.txt")
def shop_robots(request: Request, key: str):
    sh = shop_by_key(key)
    host = f"{request.url.scheme}://{request.url.netloc}{base_url(request, sh)}"
    return Response(f"User-agent: *\nDisallow: {base_url(request, sh)}/kasse\nDisallow: {base_url(request, sh)}/warenkorb\n"
                    f"Sitemap: {host}/sitemap.xml\n", media_type="text/plain")


# ---------------------------------------------------------------- E-Mails

def _legal_text(s, sh: ShopConfig, slug: str) -> str:
    pg = pages(s, sh).get(slug)
    return re.sub(r"<[^>]+>", "", pg.body).strip() if pg and pg.body else ""


def _confirmation_mail(order_id: int, payment_received: bool = False):
    """Bestellbestätigung inkl. AGB und Widerrufsbelehrung (dauerhafter Datenträger)."""
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
        sh = shop_by_key(o.account_key)
        lines = "\n".join(f"{i.quantity} x {i.title}  {money(D(i.unit_price) * i.quantity)}" for i in o.items)
        ship = D(o.raw.get("versand", 0))
        bank = ""
        if o.status == "zahlung_offen" and o.payment_method == "vorkasse":
            bank = "\nBitte überweisen Sie den Betrag an:\n" + get_provider("vorkasse", sh.payments["vorkasse"]).bank_text(o) + "\n"
        intro = (f"Ihre Zahlung für die Bestellung {o.external_id} ist eingegangen – vielen Dank! Wir versenden in Kürze."
                 if payment_received else f"vielen Dank für Ihre Bestellung {o.external_id} bei {sh.name}.")
        text = (f"Guten Tag {o.buyer_name},\n\n{intro}\n\n"
                f"{lines}\nVersand: {money(ship)}\nGesamt: {money(o.total)} (inkl. MwSt.)\n\n"
                f"Lieferadresse:\n{o.ship_name}\n{o.ship_street}\n{o.ship_zip} {o.ship_city}\n{o.ship_country}\n"
                f"{bank}\nSobald Ihre Bestellung unterwegs ist, erhalten Sie eine weitere E-Mail mit der Sendungsverfolgung.\n\n"
                f"Mit freundlichen Grüßen\n{sh.name}\n\n"
                f"----- Widerrufsbelehrung -----\n{_legal_text(s, sh, 'widerruf')}\n\n"
                f"----- Allgemeine Geschäftsbedingungen -----\n{_legal_text(s, sh, 'agb')}\n")
        try:
            subject = (f"Zahlung erhalten – Bestellung {o.external_id}" if payment_received
                       else f"Ihre Bestellung {o.external_id} bei {sh.name}")
            mailer.send(_cfg, sh.company, o.buyer_email, subject, text,
                        reply_to=sh.email, bcc=sh.email)
        except Exception as e:
            o.last_error = f"Bestellbestätigung nicht gesendet: {e}"[:1000]
            s.commit()


def send_shipping_mail(cfg: Config, order, tracking_link: str):
    """Versandbestätigung an den Shop-Kunden (anstelle der Meldung an einen Marktplatz)."""
    sh = shop_by_key(order.account_key)
    text = (f"Guten Tag {order.buyer_name},\n\nIhre Bestellung {order.external_id} ist unterwegs.\n\n"
            f"Sendung verfolgen: {tracking_link}\nDHL-Sendungsnummer: {order.tracking_number}\n\n"
            f"Mit freundlichen Grüßen\n{sh.name}\n")
    mailer.send(cfg, sh.company, order.buyer_email, f"Ihre Bestellung {order.external_id} ist unterwegs", text,
                reply_to=sh.email)


def check_pending_payments():
    """Offene Online-Zahlungen abgleichen (Kunde hat z. B. den Browser vor der Rückkehr geschlossen)
    und nach 48 Stunden unbezahlte Online-Bestellungen stornieren."""
    now = datetime.utcnow()
    with SessionLocal() as s:
        pend = s.scalars(select(Order).options(selectinload(Order.items)).where(
            Order.channel == "shop", Order.status == "zahlung_offen", Order.payment_method != "vorkasse")).all()
        work = [(o.id, o.account_key, o.payment_method, o.order_date) for o in pend]
    for oid, key, method, date in work:
        sh = next((x for x in _cfg.shops if x.key == key), None)
        if not sh or method not in sh.payments:
            continue
        with SessionLocal() as s:
            o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == oid))
            try:
                paid = get_provider(method, sh.payments[method]).check(o)
            except Exception:
                paid = False
            if not paid and date < now - timedelta(hours=48):
                o.status, o.last_error = "storniert", "Zahlung nicht abgeschlossen (48 Std.)"
                s.commit()
        if paid:
            mark_paid(oid)


# ---------------------------------------------------------------- Bilder

def save_image(data: bytes, filename: str) -> str:
    ext = (Path(filename).suffix.lower() or ".jpg")[:6]
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        raise ValueError("Nur JPG, PNG, WEBP oder GIF")
    try:  # wirklich ein Bild? (verhindert z. B. als .jpg getarnte Webseiten)
        from PIL import Image
        import io as _io
        Image.open(_io.BytesIO(data)).verify()
    except Exception:
        raise ValueError("Die Datei ist kein gültiges Bild")
    if ext == ".jpeg":
        ext = ".jpg"
    name = hashlib.sha256(data).hexdigest()[:24] + ext
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    (MEDIA_DIR / name).write_bytes(data)
    return f"/media/{name}"


def seed_demo():
    """Nur im Demo-Modus: Beispieltexte und Preise, damit der Shop sofort benutzbar ist."""
    if not _cfg.demo:
        return
    with SessionLocal() as s:
        for sh in _cfg.shops:
            for slug, title in LEGAL + [("start", "Willkommen im Demo-Shop")]:
                if not s.get(ShopPage, (sh.key, slug)):
                    body = ("Gute Socken, fair produziert. Dies ist eine Demo – Bestellungen sind nicht echt."
                            if slug == "start" else f"DEMO – hier steht Ihr rechtssicherer Text ({title}).")
                    s.add(ShopPage(shop_key=sh.key, slug=slug, title=title if slug == "start" else "", body=body))
            company = s.scalar(select(Company).where(Company.key == sh.company))
            for p in s.scalars(select(Product).where(Product.company_id == company.id)).all():
                if not p.price:
                    p.price, p.shop_visible, p.sync_stock, p.stock = 19.95, True, True, 40
                    p.group = p.group or ("Sportsocken" if "SPORT" in p.sku else "Business-Socken")
                    p.content = p.content or {"title": p.name, "bullets": ["Weiche Baumwolle", "Ohne Gummidruck"],
                                              "description": "<p>Demo-Artikel.</p>", "images": []}
        s.commit()


def readiness(cfg: Config, s, sh: ShopConfig) -> list[tuple[bool, str, str]]:
    """Checkliste für den Start: (ok, Text, Link zum Beheben)."""
    import json as _json

    def filled(v):
        return bool(v) and "BITTE" not in str(v)
    company = s.scalar(select(Company).where(Company.key == sh.company))
    visible = s.scalar(select(func.count()).select_from(Product).where(
        Product.company_id == company.id, Product.shop_visible.is_(True), Product.price > 0)) or 0
    missing = missing_legal(s, sh)
    cc = next(c for c in cfg.companies if c.key == sh.company)
    pay = sh.payments or {}
    pay_ok = bool(pay) and all(filled(v) for p in pay.values() for k, v in p.items() if k != "sandbox")
    smtp_ok = filled(cc.smtp.get("host")) and filled(cc.smtp.get("password"))
    inv_ok = filled(cc.invoice.get("vat_id")) and filled(cc.invoice.get("tax_number"))
    return [
        (visible > 0, f"Artikel im Shop: {visible}", f"/shops?shop={sh.key}"),
        (not missing, "Rechtstexte vollständig" if not missing else f"Rechtstexte fehlen: {', '.join(missing)}", f"/shops?shop={sh.key}"),
        (pay_ok, f"Zahlungsarten: {', '.join(pay) or 'keine'}" + ("" if pay_ok else " – Angaben unvollständig"), "/einstellungen?tab=zahlung"),
        (smtp_ok, "E-Mail-Versand eingerichtet" if smtp_ok else "E-Mail-Versand fehlt – Kunden bekommen sonst keine Bestätigung", "/einstellungen?tab=firma"),
        (inv_ok, "Rechnungsdaten (USt-IdNr., Steuernummer) eingetragen" if inv_ok else "Rechnungsdaten fehlen (USt-IdNr., Steuernummer)", "/einstellungen?tab=firma"),
        (filled(cc.invoice.get("footer")), "Fußzeile der Rechnung ausgefüllt" if filled(cc.invoice.get("footer"))
         else "Fußzeile der Rechnung fehlt (Geschäftsführer, HRB, Bank)", "/einstellungen?tab=firma"),
        (bool(sh.domain), f"Domain: {sh.domain or 'keine (nur Vorschau)'}", ""),
    ]


# ---------------------------------------------------------------- Google Merchant Center

@router.get("/shop/{key}/google-feed.xml")
def google_feed(request: Request, key: str):
    """Produkt-Feed für Google Merchant Center (kostenlose Einträge und Shopping-Anzeigen).
    Je Variante und Pack-Größe ein Eintrag; Varianten sind über item_group_id verbunden."""
    from xml.sax.saxutils import escape as x
    sh = shop_by_key(key)
    host = f"{request.url.scheme}://{request.url.netloc}"
    base = host + base_url(request, sh)
    with SessionLocal() as s:
        company = s.scalar(select(Company).where(Company.key == sh.company))
        items = group_products(visible_products(s, sh), reserved(s, company.id))
    ship = sh.shipping.get("DE", {})
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<rss version="2.0" xmlns:g="http://base.google.com/ns/1.0"><channel>',
           f"<title>{x(sh.name)}</title><link>{x(base)}/</link><description>{x(sh.name)}</description>"]
    for i in items:
        desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", i["description"])).strip()[:4900]
        imgs = [host + im["url"] if im["url"].startswith("/") else im["url"] for im in i["images"]]
        kids = any(w in i["text"] for w in ("kinder", "baby", "kita"))
        for v in i["variants"]:
            parts = [p.strip() for p in (v.variant_label or "").split(" / ") if p.strip()]
            color = next((p for p in parts if not re.search(r"\d", p)), "")
            size = next((p for p in parts if re.search(r"\d", p)), "")
            avail = "out_of_stock" if (v._available is not None and v._available <= 0) else "in_stock"
            for n, disc in packs_for(sh, v):
                price = pack_unit_price(v.price, disc) * n
                title = i["title"] + (f" – {n}er-Pack" if n > 1 else "") + (f" – {color}" if color else "") + (f" – Gr. {size}" if size else "")
                link = f"{base}/p/{i['slug']}?" + "&".join(f"{k}={quote_plus(val)}" for k, val in (("farbe", color), ("groesse", size), ("pack", str(n))) if val and (k != "pack" or n > 1))
                e = ["<item>", f"<g:id>{x(v.sku + (f'-P{n}' if n > 1 else ''))}</g:id>", f"<g:title>{x(title[:150])}</g:title>",
                     f"<g:description>{x(desc)}</g:description>", f"<g:link>{x(link)}</g:link>",
                     f"<g:item_group_id>{x(i['key'])}</g:item_group_id>", f"<g:availability>{avail}</g:availability>",
                     f"<g:price>{price:.2f} EUR</g:price>", f"<g:brand>{x(i['main'].brand or sh.name)}</g:brand>",
                     "<g:condition>new</g:condition>", f"<g:google_product_category>{x(sh.google_category)}</g:google_product_category>",
                     f"<g:product_type>{x(i['group'] or 'Socken')}</g:product_type>",
                     f"<g:age_group>{'kids' if kids else 'adult'}</g:age_group>", "<g:gender>unisex</g:gender>"]
                if n > 1:
                    e.append(f"<g:multipack>{n}</g:multipack>")
                if v.ean:
                    e.append(f"<g:gtin>{x(v.ean)}</g:gtin>")
                else:
                    e.append("<g:identifier_exists>no</g:identifier_exists>")
                if color:
                    e.append(f"<g:color>{x(color)}</g:color>")
                if size:
                    e.append(f"<g:size>{x(size)}</g:size>")
                if imgs:
                    e.append(f"<g:image_link>{x(imgs[0])}</g:image_link>")
                    e += [f"<g:additional_image_link>{x(u)}</g:additional_image_link>" for u in imgs[1:10]]
                if ship:
                    cost = 0 if ship.get("free_from") is not None and price >= D(ship["free_from"]) else D(ship.get("cost", 0))
                    e.append(f"<g:shipping><g:country>DE</g:country><g:price>{cost:.2f} EUR</g:price></g:shipping>")
                e.append("</item>")
                out.append("".join(e))
    out.append("</channel></rss>")
    return Response("\n".join(out), media_type="application/xml")


# ---------------------------------------------------------------- Texte-Import (Titel, Beschreibungen, Bildnamen)

def seo_image_url(url: str, name: str, n: int) -> str:
    m = re.match(r"^/media/([0-9a-f]{24})(?:/[^/]+)?\.?(jpg|jpeg|png|webp|gif)?$", url)
    if not m:
        m2 = re.match(r"^/media/([0-9a-f]{24})\.(jpg|jpeg|png|webp|gif)$", url)
        if not m2:
            return url
        m = m2
    h, ext = m.group(1), m.group(2) or url.rsplit(".", 1)[-1]
    return f"/media/{h}/{slugify(name)[:70]}{'-' + str(n) if n > 1 else ''}.{ext}"


def apply_texts(s, company_id: int, data: dict, shop_key: str = "") -> dict:
    """Neue Texte je Produkt (über den alten Handle/Slug zugeordnet) und Regeln für Varianten."""
    products = s.scalars(select(Product).where(Product.company_id == company_id)).all()
    by_group: dict[str, list[Product]] = {}
    for p in products:
        by_group.setdefault(p.parent_sku or p.sku, []).append(p)
    done, hidden = 0, 0
    for t in data.get("products", []):
        main = next((p for p in products if p.slug == t["handle"]), None)
        if not main:
            continue
        group = by_group.get(main.parent_sku or main.sku, [main])
        old = dict(main.content or {})
        imgs = []
        for n, im in enumerate(old.get("images") or [], 1):
            alt = t.get("alt") or t["title"]
            alt_n = alt if n == 1 else f"{alt} – Ansicht {n}"
            imgs.append({**im, "alt": alt_n, "url": seo_image_url(im["url"], t.get("slug") or t["title"], n)})
        content = {**old, "title": t["title"], "description": t.get("description", old.get("description", "")),
                   "bullets": t.get("bullets", old.get("bullets", [])), "seo_title": t.get("seo_title", ""),
                   "seo_description": t.get("seo_description", ""), "images": imgs,
                   "old_slugs": sorted(set(old.get("old_slugs") or []) | ({main.slug} if main.slug and main.slug != t.get("slug") else set()))}
        for p in group:
            p.content = content
            p.name = t["title"][:500]
        main.slug = t.get("slug") or main.slug
        done += 1
    for rule in data.get("rules", []):
        if rule.get("hide_skus"):  # Artikel, die es (so) nicht mehr gibt, im Shop ausblenden
            for p in products:
                if p.sku in set(rule["hide_skus"]) and p.shop_visible:
                    p.shop_visible = False
                    hidden += 1
            continue
        size, colors = rule.get("size"), set(rule.get("only_colors") or [])
        for p in products:
            parts = [x.strip() for x in (p.variant_label or "").split(" / ")]
            if size in parts and not (colors & set(parts)):
                if p.shop_visible:
                    hidden += 1
                p.shop_visible = False
    seiten = 0
    if shop_key:
        for kind, key in (("kategorie", "kategorien"), ("marke", "marken")):
            for name, t in (data.get(key) or {}).items():
                slug = f"{kind}-{slugify(name)}"[:100]
                pg = s.get(ShopPage, (shop_key, slug)) or ShopPage(shop_key=shop_key, slug=slug)
                pg.title, pg.body = (t.get("intro") or "")[:200], t.get("text") or ""
                s.merge(pg)
                seiten += 1
    s.commit()
    return {"products": done, "hidden": hidden, "pages": seiten}
