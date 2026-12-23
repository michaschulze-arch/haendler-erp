"""Lagerbuchungen an einer Stelle: Jede Bestandsänderung steht im Lagerjournal."""
from .models import Product, StockMovement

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
