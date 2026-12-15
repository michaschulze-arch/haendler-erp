#!/usr/bin/env python3
# Aufruf: python scripts/stammdaten_zu_paket.py Stammdaten.xlsx altes-paket.json neues-paket.json
"""Baut aus 000_Marktplatz_Stammdaten_alle_Produkte.xlsx ein Produktpaket (JSON) für den Shop:
je Marke + Produktart + Packgröße ein Produkt, Farben und Größen als Varianten."""
import json, re, sys, unicodedata
from collections import OrderedDict
import openpyxl

stamm, alt, ziel = sys.argv[1:4]
wb = openpyxl.load_workbook(stamm, read_only=True)
rows = list(wb["Produkte"].iter_rows(values_only=True))
R = [dict(zip(rows[0], r)) for r in rows[1:] if r[0]]
old = json.load(open(alt, encoding="utf-8"))
old_by_sku = {v["sku"]: p for p in old for v in p["variants"]["nodes"]}

def slug(t):
    t = t.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", t)).strip("-")[:80]

def size_key(s):
    m = re.match(r"(\d+)", str(s or "")); return int(m.group(1)) if m else 999

def generic(r, text):
    """Farbe und Größe aus einem Variantentext entfernen."""
    f, g = str(r["Farbe"] or ""), str(r["Größe (EU)"] or "")
    text = re.sub(r"^<p><b>[^<]*</b></p>", "", text or "")
    text = re.sub(r"Sie erhalten (\d+) Paar in Größe [^.<]+\.", r"Sie erhalten \1 Paar.", text)
    text = re.sub(r"<br><b>Größe:</b>[^<]*(<b>Farbe:</b>[^<]*)?(<b>Inhalt:</b>[^<]*)?", "", text)
    if f:
        text = text.replace(f" in {f}", "")
    return text.replace(" ·  · ", " · ")

# Gleiche Ware unter zwei Artikelnummern (Marke, Art, Pack, Farbe, Größe gleich): im Shop nur eine zeigen
best, dropped = {}, []
for r in R:
    k = (r["Marke"], r["Produktart"], int(r["Paar pro Packung"] or 1), str(r["Farbe"]), str(r["Größe (EU)"]))
    rank = (r["SKU"] not in old_by_sku, -(int(r["Bestand"] or 0)), r["SKU"])
    if k not in best or rank < best[k][0]:
        if k in best:
            dropped.append(best[k][1]["SKU"])
        best[k] = (rank, r)
    else:
        dropped.append(r["SKU"])
R = [v[1] for v in best.values()]
json.dump(sorted(dropped), open(ziel.replace(".json", "-doppelt.json"), "w"), indent=0)

groups = OrderedDict()
for r in R:
    n = int(r["Paar pro Packung"] or 1)
    groups.setdefault((r["Marke"], r["Produktart"], n), []).append(r)

out, used = [], set()
for (marke, art, n), rs in groups.items():
    oldp = next((old_by_sku[r["SKU"]] for r in rs if r["SKU"] in old_by_sku), None)
    if oldp:  # bestehendes Produkt: Adresse und erste Variante beibehalten
        first = oldp["variants"]["nodes"][0]["sku"]
        rs.sort(key=lambda r: (r["SKU"] != first, str(r["Farbe"]), size_key(r["Größe (EU)"])))
    else:
        rs.sort(key=lambda r: (str(r["Farbe"]), size_key(r["Größe (EU)"])))
    t0 = rs[0]["Titel"]
    title = re.sub(r"\s+–\s+[^–]+\s+–\s+Größe\s+\S+$", "", t0).strip()
    handle = oldp["handle"] if oldp else slug(title)
    while handle in used:
        handle += "-2"
    used.add(handle)
    farben = list(OrderedDict.fromkeys(str(r["Farbe"] or "") for r in rs))
    imgs = []
    for f in farben:  # je Farbe das erste echte Produktfoto
        rf = next(r for r in rs if str(r["Farbe"] or "") == f)
        for i in range(1, 9):
            u = rf[f"Bild {i}"]
            if u and "pflege" not in u.lower() and u not in imgs:
                imgs.append(u); break
    for i in range(1, 9):  # weitere Ansichten der ersten Variante, Pflegegrafik zuletzt
        u = rs[0][f"Bild {i}"]
        if u and u not in imgs and "pflege" not in u.lower():
            imgs.append(u)
    care = next((rs[0][f"Bild {i}"] for i in range(1, 9) if rs[0][f"Bild {i}"] and "pflege" in rs[0][f"Bild {i}"].lower()), None)
    imgs = imgs[:9] + ([care] if care else [])
    bullets = [generic(rs[0], rs[0][f"Bulletpoint {i}"]) for i in range(1, 6) if rs[0][f"Bulletpoint {i}"]]
    bullets = [re.sub(r"EU \S+ \(ca\.[^)]*\) – ", "", b) for b in bullets]
    tags = sorted({w for r in rs for w in str(r["Suchbegriffe"] or "").split() if not re.search(r"\d", w)} - {f.lower() for f in farben})
    out.append({
        "title": title, "handle": handle, "vendor": marke, "productType": art, "status": "ACTIVE",
        "tags": tags[:40], "descriptionHtml": generic(rs[0], rs[0]["Beschreibung (HTML)"]), "bullets": bullets,
        "seo": {"title": title[:70], "description": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", generic(rs[0], rs[0]["Beschreibung (HTML)"])))[:155].strip()},
        "options": [{"name": "Farbe", "values": farben}, {"name": "Größe", "values": sorted({str(r["Größe (EU)"]) for r in rs}, key=size_key)}],
        "media": {"nodes": [{"image": {"url": u}, "alt": f"{title} – Bild {k}" if k > 1 else title} for k, u in enumerate(imgs, 1)]},
        "variants": {"nodes": [{
            "sku": r["SKU"], "title": f"{r['Farbe']} / {r['Größe (EU)']}", "price": f"{float(r['Preis brutto (€)']):.2f}",
            "barcode": str(r["EAN"] or ""), "weight_g": int(r["Gewicht (g)"] or 0),
            "selectedOptions": [{"name": "Farbe", "value": str(r["Farbe"])}, {"name": "Größe", "value": str(r["Größe (EU)"])}],
            "inventoryQuantity": int(r["Bestand"] or 0)} for r in rs]},
    })
json.dump(out, open(ziel, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
from collections import Counter
print(len(out), "Produkte,", sum(len(p["variants"]["nodes"]) for p in out), "Varianten,", sum(len(p["media"]["nodes"]) for p in out), "Bilder")
print(Counter(p["vendor"] for p in out))
