"""Auswertungen: Umsatz und Absatz je Zeitraum, Kanal und Artikel – und Einkaufsplanung (z. B. für Atut).
Datenbasis ist die Tabelle sales_lines: einmal aus dem Billbee-Archiv aufgebaut, laufend aus den ERP-Bestellungen ergänzt."""
import math
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import selectinload

from .models import BillbeeArchive, Order, Product, SalesLine

PLATFORM = {"amazon": "Amazon", "otto": "OTTO Market", "ebay": "eBay", "shopify": "Shopify", "shop": "Eigener Shop",
            "shopware5": "Shopware 5", "kaufland": "Kaufland", "aboutyou": "About You",
            "jtlwawi": "JTL", "temu": "Temu", "tiktok": "TikTok Shop"}
SKIP_STATES = {6, 8}  # Billbee: gelöscht, storniert


def rebuild_from_archive(s, company_id: int, log=print) -> int:
    """Billbee-Archiv → sales_lines (einmalig bzw. nach neuem Archiv-Lauf). Storno/gelöscht wird ausgelassen."""
    s.execute(delete(SalesLine).where(SalesLine.company_id == company_id, SalesLine.source == "billbee"))
    s.commit()
    n, batch, last_id = 0, [], ""
    # Seitenweise nach id lesen statt mit Server-Cursor: ein commit() mitten im Lesen schließt den Cursor
    # ("named cursor isn't valid anymore"). So bleibt nie ein Cursor über einen commit hinweg offen.
    while True:
        rows = s.scalars(select(BillbeeArchive).where(BillbeeArchive.company_id == company_id, BillbeeArchive.billbee_id > last_id)
                         .order_by(BillbeeArchive.billbee_id).limit(500)).all()
        if not rows:
            break
        last_id = rows[-1].billbee_id
        for row in rows:
            _archive_row(row, company_id, batch)
        s.expunge_all()  # gelesene Archivzeilen (mit großem JSON) nicht im Speicher halten
        n_new = len(batch)
        if n_new >= 5000:
            s.add_all(batch)
            s.commit()
            n += n_new
            batch = []
            log(f"  {n} Positionen …")
    s.add_all(batch)
    s.commit()
    # dieselbe Bestellung kam schon per CSV: nicht doppelt zählen
    s.execute(delete(SalesLine).where(SalesLine.company_id == company_id, SalesLine.source == "csv",
                                      SalesLine.order_ref.in_(select(SalesLine.order_ref).where(
                                          SalesLine.company_id == company_id, SalesLine.source == "billbee"))))
    s.commit()
    return n + len(batch)


def _archive_row(row, company_id, batch):
    if row.state in SKIP_STATES or not row.order_date:
        return
    for it in (row.raw or {}).get("OrderItems") or []:
        if it.get("IsCoupon"):
            continue
        p = it.get("Product") or {}
        batch.append(SalesLine(company_id=company_id, day=row.order_date, source="billbee", order_ref=row.order_number,
                               platform=row.platform or "", shop=row.shop or "", sku=(p.get("SKU") or it.get("InvoiceSKU") or "")[:100],
                               ean=str(p.get("EAN") or "")[:20], title=(p.get("Title") or "")[:300],
                               qty=int(float(it.get("Quantity") or 0)), gross=float(it.get("TotalPrice") or 0)))


def refresh_from_orders(s, days: int = 120) -> int:
    """ERP-Bestellungen der letzten `days` Tage neu einlesen (ohne die, die schon im Billbee-Archiv stehen)."""
    since = datetime.utcnow() - timedelta(days=days)
    s.execute(delete(SalesLine).where(SalesLine.source == "erp", SalesLine.day >= since))
    archived = {r for (r,) in s.execute(select(SalesLine.order_ref).where(SalesLine.source.in_(("billbee", "csv")),
                                                                          SalesLine.day >= since - timedelta(days=5))).all()}
    orders = s.scalars(select(Order).options(selectinload(Order.items))
                       .where(Order.order_date >= since, Order.status.notin_(["storniert", "zahlung_offen"]))).all()
    skus = {i.sku for o in orders for i in o.items if i.sku}
    eans = {p.sku: p.ean for p in s.scalars(select(Product).where(Product.sku.in_(skus)))} if skus else {}
    n = 0
    for o in orders:
        if o.external_id in archived:
            continue
        platform = (o.channel_status.split(" · ")[0] if o.channel == "billbee" else PLATFORM.get(o.channel, o.channel))
        for i in o.items:
            s.add(SalesLine(company_id=o.company_id, day=o.order_date, source="erp", order_ref=o.external_id,
                            platform=platform[:50], sku=(i.sku or "")[:100],
                            shop=str((o.raw or {}).get("shop") or "" if o.channel == "billbee" else o.account_key)[:100], ean=(eans.get(i.sku) or "")[:20],
                            title=(i.title or "")[:300], qty=int(i.quantity or 0),
                            gross=float(i.unit_price or 0) * int(i.quantity or 0)))
            n += 1
    s.commit()
    return n


def _filters(stmt, company_id, platform):
    if company_id:
        stmt = stmt.where(SalesLine.company_id == company_id)
    if platform:
        stmt = stmt.where(SalesLine.platform == platform)
    return stmt


def kpis(s, von: datetime, bis: datetime, company_id=None, platform="") -> dict:
    st = _filters(select(func.coalesce(func.sum(SalesLine.gross), 0), func.coalesce(func.sum(SalesLine.qty), 0),
                         func.count(func.distinct(SalesLine.order_ref)))
                  .where(SalesLine.day >= von, SalesLine.day < bis), company_id, platform)
    umsatz, menge, best = s.execute(st).one()
    return {"umsatz": float(umsatz), "menge": int(menge), "bestellungen": int(best),
            "warenkorb": float(umsatz) / best if best else 0.0}


def monthly(s, months: int = 24, company_id=None, platform="") -> list[dict]:
    start = (datetime.utcnow().replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = s.execute(_filters(select(SalesLine.day, SalesLine.gross, SalesLine.qty).where(SalesLine.day >= start),
                              company_id, platform)).all()
    agg = defaultdict(lambda: [0.0, 0])
    for day, gross, qty in rows:
        agg[day.strftime("%Y-%m")][0] += float(gross or 0)
        agg[day.strftime("%Y-%m")][1] += int(qty or 0)
    out, d = [], start
    while d <= datetime.utcnow():
        k = d.strftime("%Y-%m")
        out.append({"monat": k, "umsatz": round(agg[k][0], 2), "menge": agg[k][1]})
        d = (d + timedelta(days=32)).replace(day=1)
    return out


def by_platform(s, von, bis, company_id=None) -> list[dict]:
    rows = s.execute(_filters(select(SalesLine.platform, func.sum(SalesLine.gross), func.sum(SalesLine.qty),
                                     func.count(func.distinct(SalesLine.order_ref)))
                              .where(SalesLine.day >= von, SalesLine.day < bis), company_id, "")
                     .group_by(SalesLine.platform).order_by(func.sum(SalesLine.gross).desc())).all()
    total = sum(float(r[1] or 0) for r in rows) or 1
    return [{"kanal": r[0] or "?", "umsatz": float(r[1] or 0), "menge": int(r[2] or 0), "bestellungen": int(r[3] or 0),
             "anteil": float(r[1] or 0) / total * 100} for r in rows]


def _product_index(s, company_id=None):
    st = select(Product)
    if company_id:
        st = st.where(Product.company_id == company_id)
    prods = s.scalars(st.options(selectinload(Product.supplier))).all()
    return {p.sku: p for p in prods}, {p.ean: p for p in prods if p.ean}


def top_articles(s, von, bis, company_id=None, platform="", limit=100, brand="") -> list[dict]:
    rows = s.execute(_filters(select(SalesLine.sku, SalesLine.ean, func.max(SalesLine.title), func.sum(SalesLine.qty),
                                     func.sum(SalesLine.gross))
                              .where(SalesLine.day >= von, SalesLine.day < bis), company_id, platform)
                     .group_by(SalesLine.sku, SalesLine.ean)).all()
    by_sku, by_ean = _product_index(s, company_id)
    agg = {}
    for sku, ean, title, qty, gross in rows:
        p = by_sku.get(sku) or by_ean.get(ean)  # alte Billbee-SKUs über die EAN dem heutigen Artikel zuordnen
        key = p.sku if p else (sku or ean or title)
        a = agg.setdefault(key, {"sku": key, "titel": (p.name if p and p.name else title) or "", "marke": p.brand if p else "",
                                 "menge": 0, "umsatz": 0.0, "bestand": p.stock if p else None})
        a["menge"] += int(qty or 0)
        a["umsatz"] += float(gross or 0)
    out = sorted(agg.values(), key=lambda a: -a["umsatz"])
    if brand:
        out = [a for a in out if (a["marke"] or "").lower().startswith(brand.lower())]
    total = sum(a["umsatz"] for a in out) or 1
    for a in out:
        a["anteil"] = a["umsatz"] / total * 100
    return out[:limit]


SAFETY_DAYS = 14  # Puffer, falls der Lieferant später liefert oder mehr verkauft wird


def planning(s, company_id=None, supplier_id=None, brand="", lead_days=None, cover_days=60,
             skip_auto: bool = False) -> list[dict]:
    """Bestellvorschlag je Artikel: Bedarf für Lieferzeit + gewünschte Reichweite, mit Saisonfaktor aus dem Vorjahr.
    Vorschlag = Bedarf + Mindestbestand − Bestand − bereits bestellt (gerundet auf Nachbestellmenge)."""
    from .purchasing import _on_order, _reserved
    now = datetime.utcnow()
    by_sku, by_ean = _product_index(s, company_id)
    prods = list(by_sku.values())
    if supplier_id:
        prods = [p for p in prods if p.supplier_id == supplier_id]
    if brand:
        prods = [p for p in prods if (p.brand or "").lower().startswith(brand.lower())]
    if not prods:
        return []
    since = now - timedelta(days=400)
    rows = s.execute(select(SalesLine.sku, SalesLine.ean, SalesLine.day, SalesLine.qty).where(SalesLine.day >= since)).all()
    sales = defaultdict(list)
    for sku, ean, day, qty in rows:
        p = by_sku.get(sku) or by_ean.get(ean)
        if p:
            sales[p.id].append((day, int(qty or 0)))
    on_order, reserved = _on_order(s, skip_auto), _reserved(s)
    out = []
    for p in prods:
        lead = lead_days if lead_days is not None else (p.supplier.lead_time_days if p.supplier else 30)
        days = lead + cover_days
        lst = sales.get(p.id, [])
        last30 = sum(q for d, q in lst if d >= now - timedelta(days=30))
        last90 = sum(q for d, q in lst if d >= now - timedelta(days=90))
        last365 = sum(q for d, q in lst if d >= now - timedelta(days=365))
        # Saison: wie viel lief im Vorjahr in den kommenden `days` Tagen im Vergleich zum Vorjahres-Durchschnitt?
        ly_start, ly_end = now - timedelta(days=365), now - timedelta(days=365 - days)
        ly_next = sum(q for d, q in lst if ly_start <= d < ly_end)
        season = (ly_next / days) / (last365 / 365) if last365 >= 20 and ly_next else 1.0
        season = max(0.5, min(season, 2.5))
        daily = last90 / 90 if last90 else last365 / 365
        need = math.ceil(daily * season * days)
        stock = p.stock or 0
        ordered = on_order.get(p.id, 0)
        available = stock - reserved.get((p.sku, p.company_id), 0)
        suggest = max(0, need + (p.min_stock or 0) - available - ordered)
        # Jetzt bestellen? Reicht es nicht mehr für Lieferzeit + Sicherheitstage (oder Mindestbestand erreicht)
        due = bool(suggest) and (daily > 0 or (p.min_stock or 0) > 0) and \
            available + ordered <= math.ceil(daily * season * (lead + SAFETY_DAYS)) + (p.min_stock or 0)
        step = p.reorder_qty or 10
        if suggest:
            suggest = int(math.ceil(suggest / step) * step)
        reach = int(stock / daily) if daily else None
        out.append({"id": p.id, "sku": p.sku, "titel": p.name, "marke": p.brand or "", "bestand": stock, "bestellt": ordered,
                    "v30": last30, "v90": last90, "v365": last365, "tag": round(daily, 2), "saison": round(season, 2),
                    "reichweite": reach, "lieferzeit": lead, "bedarf": need, "vorschlag": suggest,
                    "lieferant": p.supplier.name if p.supplier else "",
                    "lieferant_id": p.supplier_id, "faellig": due, "ek": float(p.purchase_price or 0),
                    "wert": suggest * float(p.purchase_price or 0)})
    out.sort(key=lambda r: (r["reichweite"] if r["reichweite"] is not None else 99999, -r["v90"]))
    return out


def profit(s, von, bis, company_id=None, platform="", vat=19.0, fee=0.0, shipping=0.0) -> dict:
    """Verkaufserlös gegen Einkaufspreis. Erlös netto = brutto / (1 + MwSt.), Gebühr in % vom Bruttoerlös,
    Versand und Verpackung pauschal je Bestellung. Zeilen ohne Erlös oder Einkaufspreis zählen nicht mit."""
    rows = s.execute(_filters(select(SalesLine.company_id, SalesLine.sku, SalesLine.ean, SalesLine.title,
                                     SalesLine.qty, SalesLine.gross, SalesLine.order_ref)
                              .where(SalesLine.day >= von, SalesLine.day < bis, SalesLine.gross > 0),
                              company_id, platform)).all()
    indexes, arts, missing, orders = {}, {}, {}, set()
    skipped = 0.0
    for cid, sku, ean, title, qty, gross, ref in rows:
        by_sku, by_ean = indexes.setdefault(cid, _product_index(s, cid))
        p = by_sku.get(sku) or by_ean.get(ean)
        qty, gross = int(qty or 0), float(gross or 0)
        if not p or not p.purchase_price:
            skipped += gross
            if p:
                m = missing.setdefault(p.id, {"id": p.id, "sku": p.sku, "titel": p.name, "umsatz": 0.0})
                m["umsatz"] += gross
            continue
        a = arts.setdefault(p.id, {"sku": p.sku, "titel": p.name or title, "menge": 0, "brutto": 0.0, "netto": 0.0,
                                   "ware": 0.0, "gebuehr": 0.0})
        net = gross / (1 + vat / 100)
        a["menge"] += qty
        a["brutto"] += gross
        a["netto"] += net
        a["ware"] += qty * float(p.purchase_price)
        a["gebuehr"] += gross * fee / 100
        orders.add((cid, ref))
    out = list(arts.values())
    for a in out:
        a["gewinn"] = a["netto"] - a["ware"] - a["gebuehr"]
        a["marge"] = a["gewinn"] / a["netto"] * 100 if a["netto"] else 0
    out.sort(key=lambda a: a["gewinn"])  # Verlustbringer zuerst
    total = {k: sum(a[k] for a in out) for k in ("brutto", "netto", "ware", "gebuehr", "gewinn")}
    total["versand"] = len(orders) * shipping
    total["gewinn"] -= total["versand"]
    total["marge"] = total["gewinn"] / total["netto"] * 100 if total["netto"] else 0
    return {"artikel": out, "summe": total, "ohne_ek": sorted(missing.values(), key=lambda m: -m["umsatz"]),
            "nicht_gerechnet": skipped}


MONATE = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"]


def _year_back(d: datetime, years: int = 1) -> datetime:
    try:
        return d.replace(year=d.year - years)
    except ValueError:  # 29. Februar
        return d.replace(year=d.year - years, day=28)


def _matcher(s, company_id, search: str):
    """Gibt für eine Verkaufszeile den Artikelnamen zurück, wenn sie zur Suche passt, sonst None.
    Alle Wörter müssen vorkommen – in Verkaufstitel, Artikelnummer, EAN oder den Daten des Artikels
    (Name, Marke, Gruppe, Hauptartikel). So zählen alle Varianten eines Artikels mit."""
    words = search.lower().split()
    indexes: dict = {}

    def match(cid, sku, ean, title):
        by_sku, by_ean = indexes.setdefault(cid, _product_index(s, cid))
        p = by_sku.get(sku) or by_ean.get(ean)
        if words:
            text = [sku, ean, title]
            if p:
                main = by_sku.get(p.parent_sku)
                text += [p.sku, p.ean, p.name, p.brand, p.group, p.parent_sku, p.variant_label,
                         main.name if main else ""]
            text = " ".join(x for x in text if x).lower()
            if not all(w in text for w in words):
                return None
        if not p:
            return f"{sku or ean or '–'} · {(title or '')[:80]}"
        label = f" ({p.variant_label})" if p.variant_label else ""
        return f"{p.sku} · {p.name[:80]}{label}"

    return match


def statistics(s, view: str, company_id=None, platform="", shops: list[str] | None = None, now=None, search: str = "") -> dict:
    """Umsatz je Tag (30), Woche (13) oder Monat (12) gegenüber dem Vorjahr, dazu „bisher“-Vergleiche.
    Tage und Wochen werden mit demselben Wochentag verglichen (52 Wochen zurück)."""
    now = now or datetime.utcnow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week, month = today - timedelta(days=today.weekday()), today.replace(day=1)
    year = timedelta(weeks=52)
    stmt = select(SalesLine.day, SalesLine.gross, SalesLine.platform, SalesLine.shop, SalesLine.qty,
                  SalesLine.sku, SalesLine.ean, SalesLine.title, SalesLine.company_id).where(
        SalesLine.day >= _year_back(month, 2), SalesLine.day <= now)
    if shops is not None:
        stmt = stmt.where(SalesLine.shop.in_(shops))
    found = _matcher(s, company_id, search)
    rows = []
    for d, g, p, sh, qty, sku, ean, title, cid in s.execute(_filters(stmt, company_id, platform)):
        article = found(cid, sku, ean, title)
        if article is not None:
            rows.append((d, float(g or 0), p or "–", sh or "", int(qty or 0), article))

    def total(a, b):
        return sum(r[1] for r in rows if a <= r[0] < b)

    def pieces(a, b):
        return sum(r[4] for r in rows if a <= r[0] < b)

    end = now + timedelta(seconds=1)
    prev_month = (month - timedelta(days=1)).replace(day=1)
    tiles = [
        {"titel": "Heute bisher", "wert": total(today, end), "vergleiche": [
            ("gleicher Tag letzte Woche", total(today - timedelta(7), end - timedelta(7))),
            ("Vorjahr", total(today - year, end - year))]},
        {"titel": "Diese Woche bisher", "wert": total(week, end), "vergleiche": [
            ("letzte Woche", total(week - timedelta(7), end - timedelta(7))),
            ("Vorjahr", total(week - year, end - year))]},
        {"titel": "Dieser Monat bisher", "wert": total(month, end), "vergleiche": [
            ("Vormonat", total(prev_month, min(prev_month + (end - month), month))),
            ("Vorjahr", total(_year_back(month), _year_back(end)))]},
    ]
    points = []
    if view == "monat":
        start = month
        for _ in range(11):
            start = (start - timedelta(days=1)).replace(day=1)
        while start <= month:
            nxt = (start + timedelta(days=32)).replace(day=1)
            a, b = _year_back(start), _year_back(min(nxt, end))
            points.append({"label": MONATE[start.month - 1], "voll": f"{MONATE[start.month - 1]} {start.year}",
                           "jetzt": total(start, min(nxt, end)), "vorjahr": total(a, b),
                           "stueck": pieces(start, min(nxt, end)), "stueck_vj": pieces(a, b)})
            start = nxt
    else:
        step, count, first = (timedelta(7), 13, week) if view == "woche" else (timedelta(1), 30, today)
        for i in range(count - 1, -1, -1):
            a = first - step * i
            b = min(a + step, end)
            label = f"KW{a.isocalendar()[1]}" if view == "woche" else f"{a:%d.%m.}"
            points.append({"label": label, "voll": f"Woche ab {a:%d.%m.%Y}" if view == "woche" else f"{a:%d.%m.%Y}",
                           "jetzt": total(a, b), "vorjahr": total(a - year, b - year),
                           "stueck": pieces(a, b), "stueck_vj": pieces(a - year, b - year)})
    first_day = {"monat": _year_back(month) + timedelta(days=31), "woche": week - timedelta(weeks=12)}.get(
        view, today - timedelta(days=29))
    if view == "monat":
        first_day = first_day.replace(day=1)

    def split(index):
        agg = defaultdict(lambda: [0.0, 0.0, 0, 0])
        for row in rows:
            d, g = row[0], row[1]
            if first_day <= d:
                agg[row[index]][0] += g
                agg[row[index]][2] += row[4]
            elif _year_back(first_day) <= d <= _year_back(now):
                agg[row[index]][1] += g
                agg[row[index]][3] += row[4]
        return sorted(({"name": k, "jetzt": v[0], "vorjahr": v[1], "stueck": v[2], "stueck_vj": v[3]}
                       for k, v in agg.items()), key=lambda r: (-r["jetzt"], -r["stueck"]))

    top = max([max(p["jetzt"], p["vorjahr"]) for p in points] + [1])
    magnitude = 10 ** (len(str(int(top))) - 1)
    ymax = next(f * magnitude for f in (1, 2, 2.5, 5, 10) if f * magnitude >= top)
    return {"kacheln": tiles, "punkte": points, "ymax": ymax, "kanaele": split(2), "shops": split(3),
            "hat_vorjahr": any(p["vorjahr"] for p in points),
            "artikel": split(5)[:200] if search.strip() else [],
            "stueck": sum(p["stueck"] for p in points), "stueck_vj": sum(p["stueck_vj"] for p in points)}
