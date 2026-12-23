"""Labels erstellen/stornieren, Bestand buchen, Tracking an Marktplätze melden."""
import logging
import os
from datetime import datetime
from pathlib import Path

from pypdf import PdfWriter
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ..lager import set_order_booked
from ..config import Config, dhl_for_account
from ..connectors import get_connector
from ..db import SessionLocal
from ..models import Order, Product
from .dhl import DhlClient, DhlError, tracking_url

log = logging.getLogger("versand")
DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
LABEL_DIR = DATA_DIR / "labels"
BATCH_DIR = DATA_DIR / "druck"
REPORTABLE = {"amazon", "shopify", "ebay", "otto", "temu", "shopware5", "kaufland", "aboutyou", "jtlwawi", "demo", "shop"}

# zum Testen ohne DHL-Zugang austauschbar
dhl_transport = None


def _products(s, order) -> dict[str, Product]:
    skus = [i.sku for i in order.items if i.sku]
    rows = s.scalars(select(Product).where(Product.company_id == order.company_id,
                                           Product.sku.in_(skus))).all() if skus else []
    return {p.sku: p for p in rows}


def order_weight(s, order, dhl) -> int:
    prods = _products(s, order)
    w = sum((prods[i.sku].weight_g if i.sku in prods else 0) * i.quantity for i in order.items)
    if any(i.sku not in prods or not prods[i.sku].weight_g for i in order.items):
        w = max(w, dhl.default_weight_g)  # Gewicht fehlt bei einem Artikel -> Standardgewicht
    return w + dhl.packaging_weight_g


def create_label(cfg: Config, order_id: int, dhl_key: str | None = None,
                 product: str | None = None, weight_g: int | None = None) -> Path:
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
        if o.status != "neu":
            raise DhlError(f"{o.external_id}: Status ist „{o.status}“, Label nur für offene Bestellungen")
        if o.channel == "billbee":
            raise DhlError(f"{o.external_id}: kommt aus Billbee (Parallelbetrieb) – Label bitte noch in Billbee erstellen, "
                           "sonst erfährt der Marktplatz die Sendungsnummer nicht")
        dhl_key = dhl_key or o.dhl_account
        product = product or o.dhl_product
        dhl = next((d for d in cfg.dhl_accounts if d.key == dhl_key), None) if dhl_key \
            else dhl_for_account(cfg, o.account_key)
        if not dhl:
            raise DhlError(f"{o.external_id}: kein DHL-Konto für {o.account_key} eingerichtet")
        client = DhlClient(dhl, transport=dhl_transport)
        product = product or client.product_for(o.ship_country)
        weight = weight_g or order_weight(s, o, dhl)
        try:
            res = client.create_label(o, product, weight)
        except Exception as e:
            o.last_error = f"Label: {e}"[:2000]
            s.commit()
            raise DhlError(f"{o.external_id}: {e}") from e
        LABEL_DIR.mkdir(parents=True, exist_ok=True)
        path = LABEL_DIR / f"{o.id}-{res.shipment_no}.pdf"
        path.write_bytes(res.pdf)
        o.tracking_number, o.dhl_account, o.dhl_product = res.shipment_no, dhl.key, product
        o.label_path, o.label_created_at = str(path), datetime.utcnow()
        set_order_booked(s, o, True, "Versand")
        o.status, o.tracking_reported, o.last_error = "label_erstellt", False, None
        s.commit()
        log.info("Label %s für %s (%s, %s g)", res.shipment_no, o.external_id, dhl.key, weight)
    if any(a.key == o.account_key and a.channel == "aboutyou" for a in cfg.accounts) \
            and "retoure:" not in (o.note or "").lower():
        from .retouren import attach_to_shipment
        attach_to_shipment(cfg, order_id)
    if cfg.invoice_on_label:
        _invoice_after_label(cfg, order_id)
    return path


def _invoice_after_label(cfg: Config, order_id: int):
    from .. import invoicing
    acc = None
    with SessionLocal() as s:
        o = s.get(Order, order_id)
        acc = next((a for a in cfg.accounts if a.key == o.account_key), None)
        if not acc or not acc.invoices or o.invoice_id:
            return
        try:
            inv = invoicing.create_invoice(cfg, s, order_id)
            if cfg.invoice_auto_deliver:
                invoicing.deliver(cfg, s, inv.id)
        except Exception as e:
            o = s.get(Order, order_id)
            o.last_error = f"Rechnung: {e}"[:2000]
            s.commit()


def cancel_label(cfg: Config, order_id: int):
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
        if o.status != "label_erstellt" or not o.tracking_number:
            raise DhlError("Nur Labels, die noch nicht an den Marktplatz gemeldet wurden, können storniert werden")
        bought = (o.raw or {}).get("amazon_versand")
        if o.dhl_product == "amazon" and bought:
            acc = next((a for a in cfg.accounts if a.key == o.account_key), None)
            if not acc:
                raise DhlError(f"Konto {o.account_key} nicht mehr eingerichtet")
            get_connector(acc.channel, acc.credentials).cancel_shipment(bought["id"])
            set_order_booked(s, o, False, "Label storniert")
            o.raw = {k: v for k, v in o.raw.items() if k != "amazon_versand"}
            o.status, o.tracking_number, o.label_path, o.dhl_product, o.last_error = "neu", None, None, None, None
            s.commit()
            return
        dhl = next((d for d in cfg.dhl_accounts if d.key == o.dhl_account), None)
        if not dhl:
            raise DhlError(f"DHL-Konto {o.dhl_account} nicht mehr in config.yaml")
        DhlClient(dhl, transport=dhl_transport).cancel_label(o.tracking_number)
        set_order_booked(s, o, False, "Label storniert")
        o.status, o.tracking_number, o.label_path, o.last_error = "neu", None, None, None
        s.commit()


def create_labels_batch(cfg: Config, order_ids: list[int]) -> tuple[Path | None, list[str]]:
    """Mehrere Labels erstellen und zu einer PDF zum Drucken zusammenfügen."""
    paths, errors = [], []
    for oid in order_ids:
        try:
            paths.append(create_label(cfg, oid))
        except Exception as e:
            errors.append(str(e))
    return merge_pdfs(paths), errors


def merge_pdfs(paths: list[Path], prefix: str = "labels") -> Path | None:
    if not paths:
        return None
    BATCH_DIR.mkdir(parents=True, exist_ok=True)
    out = BATCH_DIR / f"{prefix}-{datetime.now():%Y%m%d-%H%M%S-%f}.pdf"
    w = PdfWriter()
    for p in paths:
        w.append(str(p))
    with open(out, "wb") as f:
        w.write(f)
    return out


def _public_tracking_url(cfg: Config, o) -> str:
    """Eigene Sendungsseite (mit Link auf sockenshoppen.de), sonst direkt DHL."""
    from ..tracking import token
    sh = next((x for x in cfg.shops if x.key == o.account_key and x.domain), None)
    if sh:  # Shop-Kunden landen auf der Sendungsseite der Shop-Domain
        return f"https://{sh.domain}/sendung/{token(cfg.secret, o.id)}"
    if cfg.public_url:
        return f"{cfg.public_url}/sendung/{token(cfg.secret, o.id)}"
    return tracking_url(o.tracking_number)


def report_pending(cfg: Config) -> list[str]:
    """Alle Labels, deren Tracking noch nicht gemeldet ist, an die Marktplätze melden."""
    msgs = []
    with SessionLocal() as s:
        ids = s.scalars(select(Order.id).where(Order.status == "label_erstellt",
                                               Order.tracking_reported.is_(False))).all()
    for oid in ids:
        with SessionLocal() as s:
            o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == oid))
            acc = next((a for a in cfg.accounts if a.key == o.account_key), None)
            if not acc or acc.channel not in REPORTABLE:
                continue
            if o.last_error and "storniert" in o.last_error:
                continue  # beim Marktplatz storniert -> nicht als versendet melden
            dhl = next((d for d in cfg.dhl_accounts if d.key == o.dhl_account), None)
            try:
                if o.dhl_product == "amazon":
                    pass  # bei Amazon gekaufte Labels meldet Amazon selbst als versendet
                elif acc.channel == "shop":
                    from ..shop import send_shipping_mail
                    send_shipping_mail(cfg, o, _public_tracking_url(cfg, o))
                else:
                    get_connector(acc.channel, acc.credentials).report_shipment(
                        o, o.tracking_number, o.label_created_at or datetime.utcnow(), "DHL",
                        _public_tracking_url(cfg, o), dhl.shipper if dhl else {})
                o.tracking_reported, o.status, o.shipped_at, o.last_error = \
                    True, "versendet", datetime.utcnow(), None
                msgs.append(f"{o.external_id}: gemeldet")
            except Exception as e:
                o.last_error = f"Versandmeldung: {e}"[:2000]
                msgs.append(f"{o.external_id}: FEHLER {e}")
            s.commit()
    for m in msgs:
        log.info(m)
    return msgs
