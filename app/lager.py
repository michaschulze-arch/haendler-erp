"""Lagerbuchungen an einer Stelle: Jede Bestandsänderung steht im Lagerjournal."""
from .models import InventoryCount, Product, StockMovement

# Bestellungen, deren Ware noch im Regal liegt, aber schon vergeben ist
RESERVED = ("neu", "zahlung_offen", "zurueckgestellt")
# Bestellungen, deren Ware das Lager verlassen hat
GONE = ("label_erstellt", "versendet", "laden")


def book(s, p: Product, qty: int, reason: str, ref: str = "") -> None:
    if not qty:
        return
    p.stock = (p.stock or 0) + qty
    s.add(StockMovement(company_id=p.company_id, sku=p.sku, qty=qty, stock_after=p.stock,
                        reason=reason, ref=ref[:200]))


def set_stock(s, p: Product, value: int, reason: str, ref: str = "") -> None:
    book(s, p, int(value) - (p.stock or 0), reason, ref)


def set_order_booked(s, order, booked: bool, reason: str) -> None:
    """Ware einer Bestellung ab- oder zurückbuchen – nie zweimal in dieselbe Richtung."""
    # ältere Bestellungen mit Label wurden schon abgebucht, bevor es das Merkmal gab
    was = bool(order.stock_booked) or bool(order.label_path and order.status in ("label_erstellt", "versendet"))
    order.stock_booked = booked
    if was == booked:
        return
    skus = [i.sku for i in order.items if i.sku]
    products = {p.sku: p for p in s.query(Product).filter(Product.company_id == order.company_id,
                                                          Product.sku.in_(skus))} if skus else {}
    for i in order.items:
        if i.sku in products:
            book(s, products[i.sku], -i.quantity if booked else i.quantity, reason, order.external_id)


def count(s, company_id: int, code: str, qty: int = 1, total: bool = False) -> Product | None:
    """Scan bei der Inventur: EAN oder SKU. qty wird dazugezählt, bei total=True ersetzt es die Zählung."""
    code = code.strip()
    if not code:
        return None
    found = s.query(Product).filter(Product.company_id == company_id, Product.sku == code).all() \
        or s.query(Product).filter(Product.company_id == company_id, Product.ean == code).all()
    if len(found) != 1:  # unbekannt oder EAN doppelt vergeben
        return None
    p = found[0]
    row = s.get(InventoryCount, p.id)
    if row is None:
        row = InventoryCount(product_id=p.id, expected=p.stock or 0, counted=0)
        s.add(row)
    row.counted = max(qty if total else row.counted + qty, 0)
    return p


def open_counts(s, company_id: int) -> list[tuple[InventoryCount, Product]]:
    return (s.query(InventoryCount, Product).join(Product, Product.id == InventoryCount.product_id)
            .filter(Product.company_id == company_id).order_by(Product.sku).all())


def finish_count(s, company_id: int, ref: str) -> int:
    """Differenzen buchen. Gebucht wird die Abweichung vom Bestand beim Zählen,
    damit Verkäufe zwischen Zählen und Buchen erhalten bleiben. Nicht gezählte Artikel bleiben unverändert."""
    n = 0
    for row, p in open_counts(s, company_id):
        if row.counted != row.expected:
            book(s, p, row.counted - row.expected, "Inventur", ref)
            n += 1
        s.delete(row)
    return n
