"""Ruft alle aktiven Konten ab und speichert neue/geänderte Bestellungen."""
import logging
from datetime import datetime, timedelta

from sqlalchemy import select

from .config import Config
from .connectors import get_connector
from .connectors.base import NOrder
from .db import SessionLocal
from .lager import RESERVED, set_order_booked
from .models import Company, Order, OrderItem, Product, SyncState

log = logging.getLogger("sync")
ADDRESS_FIELDS = ["buyer_name", "buyer_email", "ship_name", "ship_company", "ship_street",
                  "ship_street2", "ship_zip", "ship_city", "ship_country", "ship_phone"]


def ensure_companies(cfg: Config):
    with SessionLocal() as s:
        for c in cfg.companies:
            row = s.scalar(select(Company).where(Company.key == c.key))
            if row is None:
                s.add(Company(key=c.key, name=c.name))
            else:
                row.name = c.name
        s.commit()


def _upsert(s, company: Company, account_key: str, channel: str, n: NOrder, pending: list | None = None,
            known: bool = False) -> bool:
    """Speichert eine Bestellung. Gibt True zurück, wenn sie neu war."""
    o = s.scalar(select(Order).where(Order.account_key == account_key,
                                     Order.external_id == n.external_id))
    is_new = o is None
    if is_new:
        o = Order(company_id=company.id, account_key=account_key, channel=channel,
                  external_id=n.external_id, order_date=n.order_date, status="neu", tracking_reported=False)
        s.add(o)
        if channel != "billbee":
            _takeover_from_billbee(s, company, o, n)

    was = o.status
    o.channel_status = n.channel_status
    o.total, o.currency = n.total, n.currency
    o.is_prime, o.fulfilled_by_channel = n.is_prime, n.fulfilled_by_channel
    if o.anonymised_at is None:  # gelöschte Kundendaten nicht wieder einlesen
        # eigene Vermerke (gekauftes Label, Retoure, Erstattung) beim Abruf behalten
        o.raw = {**(n.raw or {}), **{k: v for k, v in (o.raw or {}).items() if k in ("amazon_versand", "erstattung", "retoure")}}
    for f in ADDRESS_FIELDS if o.anonymised_at is None else ():  # Adressen nur überschreiben, wenn etwas geliefert wurde
        val = getattr(n, f)
        if val or is_new:
            setattr(o, f, val or "")

    if n.in_store and o.status == "neu":
        o.status = "laden"  # an der Kasse verkauft, kein Versand
    if n.fulfilled_by_channel and o.status == "neu":
        o.status = "fba"  # versendet Amazon selbst
    if n.cancelled and o.status in ("neu", "fba"):
        o.status = "storniert"
    elif n.cancelled and o.status == "label_erstellt":
        o.last_error = "Beim Marktplatz storniert – Paket zurückhalten und Label stornieren!"
    elif n.shipped and o.status == "neu":
        o.status = "versendet"  # wurde außerhalb versendet (z. B. Billbee/Tricoma im Parallelbetrieb)
        o.tracking_reported = True

    if is_new or o.status == "neu":  # Positionen nur ändern, solange nichts versendet ist
        o.items.clear()
        for it in n.items:
            o.items.append(OrderItem(sku=it.sku, title=it.title, external_item_id=it.external_item_id,
                                     quantity=it.quantity, unit_price=it.unit_price))
            if it.sku and not s.scalar(select(Product).where(Product.company_id == company.id,
                                                             Product.sku == it.sku)):
                s.add(Product(company_id=company.id, sku=it.sku, name=it.title))
                s.flush()
    # außerhalb verschickt oder an der Kasse verkauft: Ware ist weg. Nicht beim ersten Abruf eines Kontos,
    # sonst würden alte Verkäufe den gerade übernommenen Bestand ein zweites Mal mindern.
    if o.status in ("versendet", "laden") and ((known and n.in_store) if is_new else was in RESERVED):
        s.flush()
        set_order_booked(s, o, True, "Im Laden verkauft" if o.status == "laden" else "Versand (extern)")
    if is_new and o.status == "neu":  # Automatik-Regeln nur für neue, offene Bestellungen
        from .rules import apply_rules
        s.flush()
        todo = apply_rules(s, o, company.key)
        if pending is not None and (todo["rechnung"] or todo["mails"]):
            pending.append((o, todo))
    return is_new


def _takeover_from_billbee(s, company: Company, o: Order, n: NOrder) -> None:
    """Kanal ist jetzt direkt angebunden, die Bestellung kam aber schon über Billbee: nicht doppelt bearbeiten."""
    twin = s.scalar(select(Order).where(Order.company_id == company.id, Order.channel == "billbee",
                                        Order.external_id == n.external_id))
    if not twin:
        return
    if twin.status == "neu":
        twin.status = "storniert"
        twin.last_error = f"Doppelt – wird jetzt über die direkte Anbindung ({o.account_key}) bearbeitet"
    else:  # über Billbee schon bearbeitet/versendet
        o.status, o.tracking_reported = "versendet", True
        o.last_error = "Schon über Billbee bearbeitet"


def run_followups(cfg: Config, pending: list) -> None:
    """Folgeaufgaben der Regeln nach dem Speichern: Rechnungen erstellen, Mails senden."""
    from . import invoicing, kundenmail
    for o, todo in pending:
        with SessionLocal() as s:
            order = s.get(Order, o.id)
            if todo["rechnung"] and not order.invoice_id:
                try:
                    invoicing.create_invoice(cfg, s, order.id)
                except Exception as e:  # noqa: BLE001
                    log.warning("Regel-Rechnung %s: %s", order.external_id, e)
            for key in todo["mails"]:
                kundenmail.send(cfg, s, order, key)


def sync_account(cfg: Config, account_key: str) -> str:
    acc = next(a for a in cfg.accounts if a.key == account_key)
    with SessionLocal() as s:
        state = s.get(SyncState, acc.key) or SyncState(account_key=acc.key)
        s.add(state)
        company = s.scalar(select(Company).where(Company.key == acc.company))
        started = datetime.utcnow()
        # 15 Minuten Überlappung, damit nichts zwischen zwei Abrufen verloren geht
        since = (state.last_sync - timedelta(minutes=15)) if state.last_sync \
            else started - timedelta(days=cfg.initial_days)
        known = state.last_sync is not None
        try:
            orders = get_connector(acc.channel, acc.credentials).fetch_orders(since)
            pending: list = []
            new = sum(_upsert(s, company, acc.key, acc.channel, n, pending, known) for n in orders)
            state.last_sync, state.last_error, state.last_count = started, None, len(orders)
            s.commit()
            run_followups(cfg, pending)
            msg = f"{acc.key}: {len(orders)} abgerufen, {new} neu"
        except Exception as e:  # ein Konto mit Fehler darf die anderen nicht stoppen
            s.rollback()
            state = s.get(SyncState, acc.key) or SyncState(account_key=acc.key)
            state.last_error = f"{datetime.utcnow():%d.%m. %H:%M} {type(e).__name__}: {e}"[:2000]
            s.add(state)
            s.commit()
            msg = f"{acc.key}: FEHLER {e}"
        log.info(msg)
        return msg


def sync_all(cfg: Config) -> list[str]:
    return [sync_account(cfg, a.key) for a in cfg.accounts if a.active]
