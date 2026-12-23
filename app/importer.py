"""Artikel per CSV übernehmen (Exporte aus Billbee, JTL, Tricoma, Shopify, Lieferantenlisten ...).

Spalten werden über ihre Überschrift erkannt (deutsch/englisch). Nur erkannte
Spalten werden übernommen; vorhandene Artikel (gleiche SKU, gleiche Firma) werden
aktualisiert, neue angelegt. Der Bestand wird nur überschrieben, wenn das beim
Import ausdrücklich angehakt ist.
"""
import csv
import io
import re

from sqlalchemy import select

from .lager import set_stock
from .models import Product, Supplier

ALIASES = {
    "sku": ["sku", "artikelnummer", "artikelnr", "artnr", "sellersku", "itemsku", "variantsku",
            "productsku", "skuartikelnummer"],
    "name": ["name", "titel", "title", "bezeichnung", "artikelname", "produktname", "artikelbezeichnung",
             "productname", "itemname"],
    "ean": ["ean", "gtin", "barcode", "ean13", "eangtin", "variantbarcode"],
    "brand": ["marke", "brand", "hersteller", "manufacturer", "vendor"],
    "group": ["produktgruppe", "gruppe", "kategorie", "category", "warengruppe", "producttype",
              "artikelgruppe", "type"],
    "stock": ["bestand", "lagerbestand", "stock", "quantity", "verfuegbar", "verfugbar",
              "verfügbar", "inventoryquantity", "menge"],
    "min_stock": ["mindestbestand", "minstock", "meldebestand", "minbestand", "minimumstock"],
    "reorder_qty": ["nachbestellmenge", "bestellmenge", "reorderqty", "reorderquantity"],
    "weight_g": ["gewicht", "weight", "gewichtg", "weightg", "gewichtkg", "weightkg", "versandgewicht",
                 "variantgrams", "grams"],
    "supplier": ["lieferant", "supplier", "lieferantenname", "suppliername"],
    "supplier_sku": ["lieferantenartikelnummer", "lieferantenartnr", "liefartnr", "supplersku",
                     "suppliersku", "supplieritemnumber", "herstellerartikelnummer", "mpn"],
    "purchase_price": ["einkaufspreis", "ek", "eknetto", "einkaufspreisnetto", "purchaseprice",
                       "cost", "costprice", "costperitem", "ekpreis"],
}
LABELS = {"sku": "SKU", "name": "Bezeichnung", "ean": "EAN", "brand": "Marke", "group": "Produktgruppe",
          "stock": "Bestand", "min_stock": "Mindestbestand", "reorder_qty": "Nachbestellmenge",
          "weight_g": "Gewicht (g)", "supplier": "Lieferant", "supplier_sku": "Lief.-Art.-Nr.",
          "purchase_price": "Einkaufspreis"}


def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]", "", (h or "").lower())


def decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def parse(text: str) -> tuple[list[str], list[list[str]]]:
    sample = text[:5000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
    except csv.Error:
        dialect = csv.excel
        dialect.delimiter = ";" if sample.count(";") > sample.count(",") else ","
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if not rows:
        return [], []
    return rows[0], rows[1:]


def detect(header: list[str]) -> dict[str, int]:
    """Feld -> Spaltenindex. Erste passende Spalte gewinnt."""
    mapping = {}
    normed = [_norm(h) for h in header]
    for field, aliases in ALIASES.items():
        for idx, h in enumerate(normed):
            if h in aliases:
                mapping.setdefault(field, idx)
                break
    return mapping


def _num(v: str) -> float | None:
    v = (v or "").strip().replace("€", "").replace(" ", "")
    if not v:
        return None
    if "," in v and "." in v:
        v = v.replace(".", "").replace(",", ".") if v.rfind(",") > v.rfind(".") else v.replace(",", "")
    else:
        v = v.replace(",", ".")
    try:
        return float(v)
    except ValueError:
        return None


def records(header, rows, mapping) -> list[dict]:
    weight_in_kg = "weight_g" in mapping and "kg" in header[mapping["weight_g"]].lower()
    out = []
    for r in rows:
        rec = {}
        for field, idx in mapping.items():
            val = r[idx].strip() if idx < len(r) else ""
            if field in ("stock", "min_stock", "reorder_qty"):
                n = _num(val)
                if n is not None:
                    rec[field] = int(n)
            elif field == "weight_g":
                n = _num(val)
                if n is not None:
                    rec[field] = int(round(n * 1000)) if weight_in_kg else int(round(n))
            elif field == "purchase_price":
                n = _num(val)
                if n is not None:
                    rec[field] = n
            elif val:
                rec[field] = val
        if rec.get("sku"):
            out.append(rec)
    return out


def preview(s, company_id: int, recs: list[dict]) -> dict:
    skus = {r["sku"] for r in recs}
    existing = set(s.scalars(select(Product.sku).where(Product.company_id == company_id,
                                                       Product.sku.in_(skus))).all()) if skus else set()
    dupes = len(recs) - len(skus)
    return {"total": len(recs), "new": len(skus - existing), "update": len(skus & existing),
            "dupes": dupes}


def apply(s, company_id: int, recs: list[dict], overwrite_stock: bool) -> dict:
    suppliers = {x.name.lower(): x for x in s.scalars(select(Supplier)).all()}
    created = updated = 0
    for r in recs:
        p = s.scalar(select(Product).where(Product.company_id == company_id, Product.sku == r["sku"]))
        if p is None:
            p = Product(company_id=company_id, sku=r["sku"])
            s.add(p)
            created += 1
        else:
            updated += 1
        for field in ("name", "ean", "brand", "group", "min_stock", "reorder_qty", "weight_g",
                      "supplier_sku", "purchase_price"):
            if field in r:
                setattr(p, field, r[field][:500] if isinstance(r[field], str) else r[field])
        if "stock" in r and (overwrite_stock or p.id is None):
            set_stock(s, p, r["stock"], "Import")
            p.sync_stock = True  # Bestand kommt aus einer gepflegten Quelle
        if r.get("supplier"):
            sup = suppliers.get(r["supplier"].lower())
            if sup is None:
                sup = Supplier(name=r["supplier"][:200])
                s.add(sup)
                suppliers[sup.name.lower()] = sup
            p.supplier = sup
        s.flush()
    s.commit()
    return {"created": created, "updated": updated}



# ---------------------------------------------------------------- Produktpaket (JSON)
# Format: Liste von Produkten wie aus der Shopify-Admin-API:
# [{title, handle, vendor, productType, descriptionHtml, seo{title,description},
#   media{nodes[{alt, image{url}}]}, variants{nodes[{sku, title, price, selectedOptions[], inventoryQuantity}]}}]

def package_preview(s, company_id: int, products: list[dict]) -> dict:
    skus = [v["sku"] for p in products for v in p.get("variants", {}).get("nodes", []) if v.get("sku")]
    existing = set(s.scalars(select(Product.sku).where(Product.company_id == company_id,
                                                       Product.sku.in_(skus))).all()) if skus else set()
    return {"products": len(products), "variants": len(skus), "new": len(set(skus) - existing),
            "update": len(set(skus) & existing),
            "images": sum(len(p.get("media", {}).get("nodes", [])) for p in products),
            "titles": [p.get("title", "") for p in products]}


def download_images(urls: list[str], save_image, log=None) -> dict:
    """Bilder parallel laden (8 gleichzeitig, max. 15 s je Bild). Ergebnis: URL -> eigene /media-Adresse.
    Nicht erreichbare Bilder werden übersprungen (die Original-Adresse bleibt dann stehen)."""
    import httpx
    from concurrent.futures import ThreadPoolExecutor
    urls = list(dict.fromkeys(u for u in urls if u))
    done: dict[str, str] = {}

    def one(c, url):
        try:
            r = c.get(url)
            r.raise_for_status()
            return url, save_image(r.content, url.split("?")[0].rsplit("/", 1)[-1])
        except Exception as e:  # noqa: BLE001
            return url, e

    with httpx.Client(timeout=httpx.Timeout(15, connect=8), follow_redirects=True,
                      limits=httpx.Limits(max_connections=8)) as c, ThreadPoolExecutor(8) as pool:
        for n, (url, res) in enumerate(pool.map(lambda u: one(c, u), urls), 1):
            if isinstance(res, str):
                done[url] = res
            elif log:
                log(f"  Bild übersprungen: {url[:90]} ({type(res).__name__})")
            if log and (n % 25 == 0 or n == len(urls)):
                log(f"Bilder: {n}/{len(urls)} geladen ({len(done)} ok)")
    return done


def package_apply(s, company_id: int, products: list[dict], save_image, take_stock: bool = False, log=None) -> dict:
    created = updated = 0
    all_urls = [((m or {}).get("image") or {}).get("url") for prod in products
                for m in prod.get("media", {}).get("nodes", [])]
    local = download_images(all_urls, save_image, log)
    images_ok = len(local)
    if True:
        for prod in products:
            variants = [v for v in prod.get("variants", {}).get("nodes", []) if v.get("sku")]
            if not variants:
                continue
            imgs = []
            for m in prod.get("media", {}).get("nodes", []):
                url = ((m or {}).get("image") or {}).get("url")
                if not url:
                    continue
                imgs.append({"url": local.get(url, url), "alt": m.get("alt") or prod.get("title", ""), "id": ""})
            seo = prod.get("seo") or {}
            content = {"title": prod.get("title", ""), "bullets": [b for b in (prod.get("bullets") or []) if b],
                       "description": prod.get("descriptionHtml") or "",
                       "keywords": ", ".join(prod.get("tags") or []), "seo_title": seo.get("title") or "",
                       "seo_description": seo.get("description") or "", "images": imgs}
            parent = variants[0]["sku"] if len(variants) > 1 else ""
            for i, v in enumerate(variants):
                p = s.scalar(select(Product).where(Product.company_id == company_id, Product.sku == v["sku"]))
                if p is None:
                    p = Product(company_id=company_id, sku=v["sku"], stock=0)
                    s.add(p)
                    created += 1
                else:
                    updated += 1
                opts = [o.get("value", "") for o in v.get("selectedOptions", []) if o.get("value") != "Default Title"]
                p.name = prod.get("title", "")[:500]
                p.brand = prod.get("vendor") or p.brand
                p.group = prod.get("productType") or p.group
                p.price = float(v.get("price") or 0)
                p.parent_sku = parent
                p.variant_label = " / ".join(opts) if opts else ("" if v.get("title") == "Default Title" else v.get("title", ""))
                p.content = content
                p.shop_visible = True
                if v.get("barcode"):
                    p.ean = str(v["barcode"])[:20]
                if v.get("weight_g"):
                    p.weight_g = int(v["weight_g"])
                if i == 0 and prod.get("handle"):
                    p.slug = prod["handle"]
                if take_stock and v.get("inventoryQuantity") is not None:
                    set_stock(s, p, max(int(v["inventoryQuantity"]), 0), "Import")
            s.flush()
            if log:
                log(f"Produkt gespeichert: {prod.get('title', '')[:70]}")
    s.commit()
    return {"created": created, "updated": updated, "images": images_ok}


TYPE_ALIASES = {"socken und boxershorts set": "Socken & Boxershorts Set", "abs babysocken": "ABS-Babysocken",
                "abs-babysocken": "ABS-Babysocken"}


def fetch_shopify_public(base_url: str, collection: str = "", vendors: list[str] | None = None) -> list[dict]:
    """Liest alle Produkte eines Shopify-Shops über die öffentliche Adresse /products.json (kein Zugang nötig)
    und wandelt sie in das Produktpaket-Format um."""
    import httpx
    base = base_url.rstrip("/")
    if not base.startswith("http"):
        base = "https://" + base
    path = f"/collections/{collection}/products.json" if collection else "/products.json"
    norm = lambda b: (b or "").replace("®", "").replace("™", "").strip().lower()  # noqa: E731
    want = {norm(v) for v in (vendors or []) if v.strip()}
    out, page = [], 1
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "haendler-erp"}) as c:
        while True:
            r = c.get(f"{base}{path}", params={"limit": 250, "page": page})
            r.raise_for_status()
            items = r.json().get("products") or []
            if not items:
                break
            for p in items:
                if want and norm(p.get("vendor")) not in want:
                    continue
                names = [o.get("name") for o in p.get("options") or []]
                variants = []
                for v in p.get("variants") or []:
                    vals = [re.sub(r"\s*-\s*", "-", x) if isinstance(x, str) and re.search(r"\d\s*-\s*\d", x) else x
                            for x in (v.get(f"option{i}") for i in (1, 2, 3))]
                    sel = [{"name": n, "value": val} for n, val in zip(names, vals) if val and val != "Default Title"]
                    variants.append({"sku": (v.get("sku") or "").strip(), "title": v.get("title") or "",
                                     "price": str(v.get("price") or "0"), "barcode": v.get("barcode") or "",
                                     "weight_g": int(v.get("grams") or 0), "selectedOptions": sel,
                                     "available": v.get("available", True)})
                out.append({"title": p.get("title", ""), "handle": p.get("handle", ""), "vendor": p.get("vendor", ""),
                            "productType": TYPE_ALIASES.get((p.get("product_type") or "").strip().lower(), p.get("product_type") or ""), "tags": p.get("tags") if isinstance(p.get("tags"), list)
                            else [t.strip() for t in (p.get("tags") or "").split(",") if t.strip()],
                            "descriptionHtml": p.get("body_html") or "", "seo": {},
                            "options": [{"name": n, "values": [re.sub(r"(\d)\s*-\s*(\d)", r"\1-\2", str(x)) for x in o.get("values", [])]} for n, o in zip(names, p.get("options") or [])],
                            "media": {"nodes": [{"image": {"url": im.get("src")}, "alt": im.get("alt") or p.get("title", "")}
                                                for im in p.get("images") or []]},
                            "variants": {"nodes": variants}})
            page += 1
            if page > 40:
                break
    return out
