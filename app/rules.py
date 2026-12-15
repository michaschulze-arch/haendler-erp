"""Automatik-Regeln wie in Billbee: Wenn eine neue Bestellung bestimmte Bedingungen erfüllt,
werden Aktionen ausgeführt (DHL-Konto/-Produkt, Merkmal, Status, Notiz, Rechnung, Mail)."""
from decimal import Decimal

from sqlalchemy import select

from .models import Order, Product, Rule

# Feld -> (Bezeichnung, Typ) – für die Dropdowns in der Oberfläche
FIELDS = {
    "kanal": ("Verkaufskanal", "text"),
    "konto": ("Konto", "text"),
    "land": ("Lieferland (z. B. DE, AT)", "text"),
    "summe": ("Bestellsumme in €", "zahl"),
    "anzahl": ("Anzahl Artikel", "zahl"),
    "gewicht": ("Gewicht in g", "zahl"),
    "sku": ("Artikelnummer (eine Position)", "text"),
    "titel": ("Artikeltitel (eine Position)", "text"),
    "prime": ("Prime-Bestellung", "janein"),
    "zahlart": ("Zahlart", "text"),
    "firma_im_namen": ("Firmenadresse (Firma ausgefüllt)", "janein"),
    "packstation": ("Packstation / Postfiliale", "janein"),
}
OPS = {
    "ist": "ist",
    "ist_nicht": "ist nicht",
    "enthaelt": "enthält",
    "enthaelt_nicht": "enthält nicht",
    "einer_von": "ist einer von (Komma-Liste)",
    "groesser": "größer als",
    "kleiner": "kleiner als",
}
ACTIONS = {
    "dhl_konto": "DHL-Konto setzen",
    "dhl_produkt": "DHL-Produkt setzen",
    "merkmal": "Merkmal hinzufügen",
    "status": "Status setzen",
    "notiz": "Notiz hinzufügen",
    "rechnung": "Rechnung sofort erstellen",
    "mail": "Kunden-Mail senden (Vorlage)",
}
STATUSES = {"neu": "Neu (versandbereit)", "zurueckgestellt": "Zurückgestellt", "laden": "Im Laden abgeholt"}


def _values(o: Order, field: str, s) -> list:
    if field == "kanal":
        return [o.channel or ""]
    if field == "konto":
        return [o.account_key or ""]
    if field == "land":
        return [o.ship_country or ""]
    if field == "summe":
        return [Decimal(str(o.total or 0))]
    if field == "anzahl":
        return [sum(int(i.quantity or 0) for i in o.items)]
    if field == "gewicht":
        skus = [i.sku for i in o.items if i.sku]
        prods = {p.sku: p for p in s.scalars(select(Product).where(Product.company_id == o.company_id,
                                                                   Product.sku.in_(skus)))} if skus else {}
        return [sum((prods[i.sku].weight_g or 0) * int(i.quantity or 0) for i in o.items if i.sku in prods)]
    if field == "sku":
        return [i.sku or "" for i in o.items]
    if field == "titel":
        return [i.title or "" for i in o.items]
    if field == "prime":
        return ["ja" if o.is_prime else "nein"]
    if field == "zahlart":
        return [o.payment_method or ""]
    if field == "firma_im_namen":
        return ["ja" if (o.ship_company or "").strip() else "nein"]
    if field == "packstation":
        t = f"{o.ship_street} {o.ship_street2} {o.ship_company}".lower()
        return ["ja" if any(w in t for w in ("packstation", "postfiliale", "paketshop")) else "nein"]
    return []


def _test(op: str, have, want: str) -> bool:
    w = (want or "").strip()
    if isinstance(have, (int, Decimal)):
        try:
            n = Decimal(w.replace(",", "."))
        except Exception:  # noqa: BLE001
            return False
        return {"ist": have == n, "ist_nicht": have != n, "groesser": have > n, "kleiner": have < n}.get(op, False)
    h = str(have).lower()
    wl = w.lower()
    if op == "ist":
        return h == wl
    if op == "ist_nicht":
        return h != wl
    if op == "enthaelt":
        return wl in h
    if op == "enthaelt_nicht":
        return wl not in h
    if op == "einer_von":
        return h in {x.strip().lower() for x in w.split(",") if x.strip()}
    if op in ("groesser", "kleiner"):
        try:
            hv, n = Decimal(h.replace(",", ".")), Decimal(wl.replace(",", "."))
        except Exception:  # noqa: BLE001
            return False
        return hv > n if op == "groesser" else hv < n
    return False


def condition_met(o: Order, c: dict, s) -> bool:
    vals = _values(o, c.get("field", ""), s)
    if not vals:
        return False
    neg = c.get("op") in ("ist_nicht", "enthaelt_nicht")
    hits = [_test(c.get("op", "ist"), v, c.get("value", "")) for v in vals]
    return all(hits) if neg else any(hits)  # „enthält nicht“ muss für alle Positionen gelten


def matches(rule: Rule, o: Order, s) -> bool:
    conds = [c for c in (rule.conditions or []) if c.get("field")]
    if not conds:
        return True
    res = [condition_met(o, c, s) for c in conds]
    return all(res) if rule.match_all else any(res)


def apply_rules(s, o: Order, company_key: str) -> dict:
    """Wendet alle aktiven Regeln auf eine Bestellung an. Gibt Folgeaufgaben zurück (Rechnung, Mails),
    die erst nach dem Speichern ausgeführt werden."""
    todo = {"rechnung": False, "mails": [], "regeln": []}
    rules = s.scalars(select(Rule).where(Rule.active.is_(True)).order_by(Rule.position, Rule.id)).all()
    for r in rules:
        if r.company_key and r.company_key != company_key:
            continue
        if not matches(r, o, s):
            continue
        r.hits = (r.hits or 0) + 1
        todo["regeln"].append(r.name)
        for a in r.actions or []:
            act, val = a.get("action"), (a.get("value") or "").strip()
            if act == "dhl_konto" and val:
                o.dhl_account = val
            elif act == "dhl_produkt" and val:
                o.dhl_product = val
            elif act == "merkmal" and val:
                tags = [t.strip() for t in (o.tags or "").split(",") if t.strip()]
                if val not in tags:
                    tags.append(val)
                o.tags = ", ".join(tags)[:300]
            elif act == "status" and val in STATUSES and o.status in ("neu", "zurueckgestellt"):
                o.status = val
            elif act == "notiz" and val:
                o.note = ((o.note or "") + ("\n" if o.note else "") + val)[:5000]
            elif act == "rechnung":
                todo["rechnung"] = True
            elif act == "mail" and val:
                todo["mails"].append(val)
        if r.stop:
            break
    return todo
