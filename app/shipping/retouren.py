"""DHL-Retourenlabels (Parcel DE Returns API v1).

Aufbau der Anfrage nach dem SDK von Netresearch zu dieser Schnittstelle (netresearch/dhl-sdk-api-parcel-de-returns).
Voraussetzung bei DHL: Retoure gebucht und in der Entwickler-App die Returns-API freigeschaltet.
"""
import base64
import io
import random
from pathlib import Path

import httpx
from pypdf import PdfWriter
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ..config import Config, dhl_for_account
from ..db import SessionLocal
from ..models import Order
from . import service
from .dhl import ISO3, DhlError, split_street

URL_PROD = "https://api-eu.dhl.com/parcel/de/shipping/returns/v1/orders"
URL_SANDBOX = "https://api-sandbox.dhl.com/parcel/de/shipping/returns/v1/orders"
# Länder außerhalb der EU bräuchten Zollangaben
EU = {"DE", "AT", "BE", "BG", "CY", "CZ", "DK", "EE", "ES", "FI", "FR", "GR", "HR", "HU", "IE", "IT", "LT", "LU",
      "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK"}


def payload(o: Order, receiver: str, weight_g: int) -> dict:
    country = (o.ship_country or "DE").upper()
    if country not in EU:
        raise DhlError(f"Retourenlabel für {country} braucht Zollangaben – bitte im DHL-Geschäftskundenportal erstellen")
    street, house = split_street(o.ship_street)
    shipper = {"name1": (o.ship_name or o.buyer_name)[:50], "addressStreet": street[:50],
               "postalCode": o.ship_zip, "city": o.ship_city[:40], "country": ISO3[country]}
    if house:
        shipper["addressHouse"] = house[:10]
    extra = [x for x in (o.ship_company, o.ship_street2) if x]
    for key, value in zip(("name2", "name3"), extra):
        shipper[key] = value[:50]
    return {"receiverId": receiver, "customerReference": o.external_id[:35], "shipper": shipper,
            "itemWeight": {"uom": "g", "value": int(weight_g)}}


def _request(dhl, body: dict, transport=None) -> tuple[str, bytes]:
    if dhl.api_key == "DEMO":
        from reportlab.lib.units import mm
        from reportlab.pdfgen import canvas
        no = "DEMORET" + "".join(random.choice("0123456789") for _ in range(12))
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(103 * mm, 150 * mm))
        c.setFont("Helvetica-Bold", 13)
        c.drawString(8 * mm, 135 * mm, "MUSTER-RETOURE – NICHT GÜLTIG")
        c.drawString(8 * mm, 120 * mm, no)
        c.save()
        return no, buf.getvalue()
    auth = base64.b64encode(f"{dhl.user}:{dhl.password}".encode()).decode()
    with httpx.Client(timeout=60, transport=transport) as client:
        r = client.post(URL_SANDBOX if dhl.sandbox else URL_PROD, params={"labelType": "SHIPMENT_LABEL"}, json=body,
                        headers={"dhl-api-key": dhl.api_key, "Authorization": f"Basic {auth}", "Accept": "application/json"})
    try:
        data = r.json()
    except ValueError:
        raise DhlError(f"DHL antwortet mit HTTP {r.status_code}: {r.text[:300]}")
    if r.status_code >= 300 or not data.get("shipmentNo") or not (data.get("label") or {}).get("b64"):
        detail = data.get("detail") or (data.get("status") or {}).get("detail") or r.text[:300]
        raise DhlError(f"DHL Retoure HTTP {r.status_code}: {detail}")
    return data["shipmentNo"], base64.b64decode(data["label"]["b64"])


def create_return_label(cfg: Config, order_id: int) -> Path:
    """Einmal je Bestellung; ein vorhandenes Label wird wiederverwendet (jedes neue kann Geld kosten)."""
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
        known = (o.raw or {}).get("retoure")
        if known and Path(known["datei"]).exists():
            return Path(known["datei"])
        if o.anonymised_at:
            raise DhlError("Kundendaten sind gelöscht")
        dhl = next((d for d in cfg.dhl_accounts if d.key == o.dhl_account), None) or dhl_for_account(cfg, o.account_key)
        if not dhl:
            raise DhlError(f"{o.external_id}: kein DHL-Konto eingerichtet")
        number, pdf = _request(dhl, payload(o, dhl.return_receiver, service.order_weight(s, o, dhl)))
        service.LABEL_DIR.mkdir(parents=True, exist_ok=True)
        path = service.LABEL_DIR / f"{o.id}-retoure.pdf"
        path.write_bytes(pdf)
        o.raw = {**(o.raw or {}), "retoure": {"nummer": number, "datei": str(path)}}
        s.commit()
        return path


def attach_to_shipment(cfg: Config, order_id: int):
    """Retourenlabel gleich mit dem Versandlabel drucken (About You verlangt die Nummer)."""
    try:
        back = create_return_label(cfg, order_id)
        with SessionLocal() as s:
            o = s.get(Order, order_id)
            w = PdfWriter()
            w.append(o.label_path)
            w.append(str(back))
            with open(o.label_path, "wb") as f:
                w.write(f)
    except Exception as e:
        with SessionLocal() as s:
            o = s.get(Order, order_id)
            o.last_error = f"Retourenlabel: {e}"[:2000]
            s.commit()
