"""Versand über Amazon kaufen (Merchant Fulfillment API v0) – vor allem für Prime durch Verkäufer."""
import base64
import gzip
import hashlib
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ..config import Config, dhl_for_account
from ..connectors import get_connector
from ..db import SessionLocal
from ..lager import set_order_booked
from ..models import Order
from . import service
from .dhl import DhlError


def _load(cfg: Config, s, order_id: int):
    o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
    acc = next((a for a in cfg.accounts if o and a.key == o.account_key), None)
    if not o or o.channel != "amazon" or not acc:
        raise DhlError("Nur für Amazon-Bestellungen aus einem eingerichteten Konto")
    if o.status != "neu" or o.fulfilled_by_channel:
        raise DhlError(f"{o.external_id}: nur für offene Bestellungen, die Sie selbst versenden")
    return o, acc, get_connector(acc.channel, acc.credentials)


def details(cfg: Config, o: Order, weight_g: int, length: float, width: float, height: float, phone: str) -> dict:
    """ShipmentRequestDetails; Absender kommt aus dem DHL-Konto bzw. den Firmendaten."""
    dhl = dhl_for_account(cfg, o.account_key)
    sender = dhl.shipper if dhl else {}
    cc = next((c for c in cfg.companies if any(a.key == o.account_key and a.company == c.key for a in cfg.accounts)), None)
    inv = (cc.invoice if cc else {}) or {}
    address = {
        "Name": sender.get("name1") or (cc.name if cc else ""),
        "AddressLine1": " ".join(filter(None, [sender.get("addressStreet"), sender.get("addressHouse")])) or inv.get("street", ""),
        "PostalCode": sender.get("postalCode") or inv.get("zip", ""),
        "City": sender.get("city") or inv.get("city", ""),
        "CountryCode": "DE",
        "Email": sender.get("email") or (cc.email if cc else ""),
        "Phone": phone or sender.get("phone", ""),
    }
    missing = [k for k, v in address.items() if not v]
    if missing:
        raise DhlError("Absenderangaben fehlen (" + ", ".join(missing) + ") – bitte im DHL-Konto bzw. bei den Firmendaten ergänzen")
    return {
        "AmazonOrderId": o.external_id,
        "ItemList": [{"OrderItemId": i.external_item_id, "Quantity": i.quantity} for i in o.items if i.external_item_id],
        "ShipFromAddress": address,
        "PackageDimensions": {"Length": length, "Width": width, "Height": height, "Unit": "centimeters"},
        "Weight": {"Value": int(weight_g), "Unit": "g"},
        "ShippingServiceOptions": {"DeliveryExperience": "DeliveryConfirmationWithoutSignature",
                                   "CarrierWillPickUp": False, "LabelFormat": "PDF"},
    }


def offers(cfg: Config, order_id: int, weight_g: int, length: float, width: float, height: float, phone: str) -> list[dict]:
    with SessionLocal() as s:
        o, _, conn = _load(cfg, s, order_id)
        return conn.shipping_services(details(cfg, o, weight_g, length, width, height, phone))


def buy(cfg: Config, order_id: int, service_id: str, offer_id: str,
        weight_g: int, length: float, width: float, height: float, phone: str):
    with SessionLocal() as s:
        o, _, conn = _load(cfg, s, order_id)
        try:
            shipment = conn.buy_label(details(cfg, o, weight_g, length, width, height, phone), service_id, offer_id)
        except Exception as e:
            o.last_error = f"Label: {e}"[:2000]
            s.commit()
            raise DhlError(f"{o.external_id}: {e}") from e
        # Kennung sofort sichern: das Label ist bezahlt und muss notfalls storniert werden können
        o.raw = {**(o.raw or {}), "amazon_versand": {
            "id": shipment["ShipmentId"], "carrier": (shipment.get("ShippingService") or {}).get("CarrierName", "")}}
        o.tracking_number = shipment.get("TrackingId") or shipment["ShipmentId"]
        o.dhl_account, o.dhl_product = None, "amazon"
        o.status, o.tracking_reported, o.last_error = "label_erstellt", False, None
        o.label_created_at = datetime.utcnow()
        set_order_booked(s, o, True, "Versand")
        s.commit()
        try:
            service.LABEL_DIR.mkdir(parents=True, exist_ok=True)
            path = service.LABEL_DIR / f"{o.id}-amazon.pdf"
            path.write_bytes(decode_label(shipment["Label"]["FileContents"]))
            o.label_path = str(path)
        except Exception as e:
            o.last_error = f"Label gekauft, aber nicht lesbar ({e}) – bitte in Seller Central drucken"
        s.commit()
    if cfg.invoice_on_label:
        service._invoice_after_label(cfg, order_id)


def decode_label(contents: dict) -> bytes:
    """Amazon liefert das Label gzip-gepackt und Base64-kodiert, Prüfsumme ist MD5 (Base64)."""
    data = base64.b64decode(contents["Contents"])
    if contents.get("Checksum") and base64.b64encode(hashlib.md5(data).digest()).decode() != contents["Checksum"]:
        # je nach Stand bezieht sich die Prüfsumme auf den entpackten Inhalt
        if base64.b64encode(hashlib.md5(gzip.decompress(data)).digest()).decode() != contents["Checksum"]:
            raise ValueError("Prüfsumme stimmt nicht")
    data = gzip.decompress(data)
    if not data.startswith(b"%PDF"):
        raise ValueError(f"kein PDF, sondern {contents.get('FileType', 'unbekannt')}")
    return data
