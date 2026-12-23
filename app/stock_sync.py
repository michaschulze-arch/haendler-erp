"""Bestandsabgleich: verfügbaren Bestand an die Verkaufskanäle melden.

Gemeldet wird je Konto:  Bestand − offene Bestellungen (aller Kanäle der Firma) − Puffer, mindestens 0.
Sicherungen:
- pro Konto in config.yaml: stock_sync: aus | vorschau | an   (Standard: aus)
- nur Artikel mit „Bestand an Kanäle melden“ (sync_stock), damit nie versehentlich 0 gemeldet wird
- es wird nur gesendet, wenn sich die Menge seit der letzten Meldung geändert hat
"""
import logging
from datetime import datetime

from sqlalchemy import func, select

from .config import Config
from .connectors import CONNECTORS, get_connector
from .lager import RESERVED
from .models import Company, Listing, Order, OrderItem, Product, StockSyncState

log = logging.getLogger("bestand")


def plan(cfg: Config, s, account_key: str) -> list[dict]:
    acc = next(a for a in cfg.accounts if a.key == account_key)
    company = s.scalar(select(Company).where(Company.key == acc.company))
    reserved = dict(s.execute(
        select(OrderItem.sku, func.sum(OrderItem.quantity)).join(Order)
        .where(Order.company_id == company.id, Order.status.in_(RESERVED))
        .group_by(OrderItem.sku)).all())
    products = s.scalars(select(Product).where(Product.company_id == company.id,
                                               Product.sync_stock.is_(True)).order_by(Product.sku)).all()
    listings = s.scalars(select(Listing).where(Listing.account_key == acc.key)).all()
    channel_skus = {sku for l in listings for sku in (l.skus or [l.sku])}
    last = {st.sku: st for st in s.scalars(select(StockSyncState)
                                           .where(StockSyncState.account_key == acc.key)).all()}
    rows = []
    for p in products:
        if channel_skus and p.sku not in channel_skus:
            continue  # Artikel wird auf diesem Kanal nicht angeboten
        res = int(reserved.get(p.sku, 0) or 0)
        qty = max(p.stock - res - acc.stock_buffer, 0)
        st = last.get(p.sku)
        rows.append({"sku": p.sku, "name": p.name, "stock": p.stock, "reserved": res,
                     "buffer": acc.stock_buffer, "qty": qty,
                     "last": st.quantity if st else None, "pushed_at": st.pushed_at if st else None,
                     "error": st.last_error if st else None,
                     "changed": st is None or st.quantity != qty or bool(st.last_error)})
    return rows


def push(cfg: Config, s, account_key: str, only_changed: bool = True) -> str:
    acc = next(a for a in cfg.accounts if a.key == account_key)
    if "stock" not in CONNECTORS[acc.channel].capabilities():
        return f"{acc.name}: Bestand melden ist für {acc.channel} nicht eingebaut"
    rows = [r for r in plan(cfg, s, acc.key) if r["changed"] or not only_changed]
    if not rows:
        return f"{acc.name}: keine Änderungen"
    listings = {sku: l for l in s.scalars(select(Listing).where(Listing.account_key == acc.key)).all()
                for sku in (l.skus or [l.sku])}
    quantities = {r["sku"]: r["qty"] for r in rows}
    try:
        result = get_connector(acc.channel, acc.credentials).push_stock(quantities, listings)
    except Exception as e:
        result = {sku: f"{type(e).__name__}: {e}" for sku in quantities}
    ok = 0
    now = datetime.utcnow()
    for sku, qty in quantities.items():
        err = result.get(sku, "keine Antwort")
        st = s.get(StockSyncState, (acc.key, sku)) or StockSyncState(account_key=acc.key, sku=sku, quantity=qty)
        if err is None:
            st.quantity, st.pushed_at, st.last_error = qty, now, None
            ok += 1
        else:
            st.last_error = str(err)[:1000]
            if st.pushed_at is None:
                st.pushed_at, st.quantity = now, -1  # noch nie erfolgreich
        s.add(st)
    s.commit()
    msg = f"{acc.name}: {ok} von {len(quantities)} Beständen gemeldet"
    log.info(msg)
    return msg


def run_automatic(cfg: Config, session_factory) -> list[str]:
    """Wird nach jedem Abruf aufgerufen – nur für Konten mit stock_sync: an."""
    msgs = []
    for acc in cfg.accounts:
        if acc.active and acc.stock_sync == "an":
            with session_factory() as s:
                try:
                    msgs.append(push(cfg, s, acc.key))
                except Exception as e:
                    msgs.append(f"{acc.name}: Bestandsabgleich FEHLER {e}")
    return msgs
