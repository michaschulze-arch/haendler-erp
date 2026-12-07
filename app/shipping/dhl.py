"""DHL Paket Deutschland – Parcel DE Shipping API v2 (Geschäftskunden).

Pro DHL-Konto nötig:
  - api_key:  aus developer.dhl.com (eigene App, API "Parcel DE Shipping (Post & Parcel Germany)")
  - user/password: Systembenutzer aus dem DHL Geschäftskundenportal
  - billing_numbers: Abrechnungsnummern je Produkt (EKP + Verfahren + Teilnahme, 14 Ziffern)
"""
import base64
import re
from dataclasses import dataclass

import httpx

from ..config import DhlAccountConfig

URL_PROD = "https://api-eu.dhl.com/parcel/de/shipping/v2/orders"
URL_SANDBOX = "https://api-sandbox.dhl.com/parcel/de/shipping/v2/orders"
PROFILE = "STANDARD_GRUPPENPROFIL"

ISO3 = {"DE": "DEU", "AT": "AUT", "CH": "CHE", "NL": "NLD", "BE": "BEL", "LU": "LUX", "FR": "FRA",
        "IT": "ITA", "ES": "ESP", "PT": "PRT", "PL": "POL", "CZ": "CZE", "DK": "DNK", "SE": "SWE",
        "FI": "FIN", "IE": "IRL", "GB": "GBR", "NO": "NOR", "HU": "HUN", "SK": "SVK", "SI": "SVN",
        "HR": "HRV", "RO": "ROU", "BG": "BGR", "GR": "GRC", "EE": "EST", "LV": "LVA", "LT": "LTU",
        "MT": "MLT", "CY": "CYP", "LI": "LIE", "US": "USA"}

PRODUCTS = {
    "V01PAK": "DHL Paket",
    "V62KP": "DHL Kleinpaket",
    "V53WPAK": "DHL Paket International",
    "V66WPI": "Warenpost International",
}


class DhlError(Exception):
    pass


@dataclass
class LabelResult:
    shipment_no: str
    pdf: bytes


def split_street(street: str) -> tuple[str, str]:
    """'Musterstraße 12a' -> ('Musterstraße', '12a'). Auch '12 Rue de ...' wird erkannt."""
    s = " ".join(street.split())
    m = re.match(r"^(.*?)[\s,]+(\d+\s*[a-zA-Z]?(?:\s*[-/]\s*\d+\s*[a-zA-Z]?)?)$", s)
    if m:
        return m.group(1).strip(" ,"), m.group(2).replace(" ", "")
    m = re.match(r"^(\d+\s*[a-zA-Z]?)[\s,]+(.*)$", s)  # Hausnummer vorne (FR, GB ...)
    if m:
        return m.group(2).strip(), m.group(1).replace(" ", "")
    return s, ""


def _find_postnumber(*texts: str) -> str:
    for t in texts:
        m = re.search(r"\b(\d{6,10})\b", t or "")
        if m:
            return m.group(1)
    return ""


def build_consignee(o, send_email: bool) -> dict:
    """Empfänger inkl. Erkennung von Packstation und Postfiliale."""
    name = (o.ship_name or o.buyer_name)[:50]
    country = ISO3.get((o.ship_country or "DE").upper(), "DEU")
    all_text = " ".join([o.ship_street, o.ship_street2, o.ship_company])

    m = re.search(r"packstation\s*(\d{3})", all_text, re.I)
    if m and country == "DEU":
        pn = _find_postnumber(o.ship_street2, o.ship_company, o.ship_street.replace(m.group(1), ""))
        if not pn:
            raise DhlError("Packstation ohne Postnummer – bitte Adresse prüfen")
        return {"name": name, "lockerID": int(m.group(1)), "postNumber": pn,
                "postalCode": o.ship_zip, "city": o.ship_city, "country": country}

    m = re.search(r"(?:postfiliale|filiale)\s*(\d{3})", all_text, re.I)
    if m and country == "DEU":
        pn = _find_postnumber(o.ship_street2, o.ship_company, o.ship_street.replace(m.group(1), ""))
        c = {"name": name, "retailID": int(m.group(1)), "postalCode": o.ship_zip,
             "city": o.ship_city, "country": country}
        if pn:
            c["postNumber"] = pn
        return c

    street, house = split_street(o.ship_street)
    c = {"name1": name, "addressStreet": street[:50], "postalCode": o.ship_zip,
         "city": o.ship_city[:40], "country": country}
    if house:
        c["addressHouse"] = house[:10]
    extra = [x for x in [o.ship_company, o.ship_street2] if x]
    if extra:
        c["name2"] = extra[0][:50]
    if len(extra) > 1:
        c["name3"] = extra[1][:50]
    if send_email and o.buyer_email and "marketplace.amazon" not in o.buyer_email:
        c["email"] = o.buyer_email
    if o.ship_phone and country != "DEU":
        c["phone"] = o.ship_phone[:20]
    return c


class DhlClient:
    def __init__(self, acc: DhlAccountConfig, transport=None):
        self.acc = acc
        self.url = URL_SANDBOX if acc.sandbox else URL_PROD
        auth = base64.b64encode(f"{acc.user}:{acc.password}".encode()).decode()
        self.client = httpx.Client(timeout=60, transport=transport, headers={
            "dhl-api-key": acc.api_key, "Authorization": f"Basic {auth}",
            "Accept-Language": "de-DE", "Accept": "application/json"})

    def product_for(self, country: str) -> str:
        return self.acc.product_domestic if (country or "DE").upper() == "DE" \
            else self.acc.product_international

    def _demo_label(self, order, product: str, weight_g: int) -> LabelResult:
        """Demo-Modus (api_key: DEMO): erzeugt ein Muster-Label lokal, ohne DHL."""
        import io
        import random
        from reportlab.lib.units import mm
        from reportlab.pdfgen import canvas
        no = "DEMO" + "".join(random.choice("0123456789") for _ in range(16))
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(103 * mm, 150 * mm))
        c.setFont("Helvetica-Bold", 16); c.drawString(8 * mm, 138 * mm, "MUSTER – KEIN GÜLTIGES LABEL")
        c.setFont("Helvetica", 10)
        y = 120
        for line in [PRODUCTS.get(product, product), f"{weight_g} g", "", "Empfänger:", order.ship_name,
                     order.ship_street, f"{order.ship_zip} {order.ship_city}", order.ship_country, "", f"Sendung: {no}"]:
            c.drawString(8 * mm, y * mm, line or ""); y -= 7
        c.rect(8 * mm, 10 * mm, 87 * mm, 20 * mm); c.drawCentredString(51.5 * mm, 18 * mm, no)
        c.save()
        return LabelResult(shipment_no=no, pdf=buf.getvalue())

    def create_label(self, order, product: str, weight_g: int) -> LabelResult:
        if self.acc.api_key == "DEMO":
            return self._demo_label(order, product, weight_g)
        billing = self.acc.billing_numbers.get(product)
        if not billing:
            raise DhlError(f"Keine Abrechnungsnummer für {product} im DHL-Konto {self.acc.key}")
        shipment = {
            "product": product,
            "billingNumber": str(billing),
            "shipper": self.acc.shipper,
            "consignee": build_consignee(order, self.acc.send_email),
            "details": {"weight": {"uom": "g", "value": int(weight_g)}},
        }
        if 8 <= len(order.external_id) <= 35:  # DHL erlaubt als Referenz nur 8–35 Zeichen
            shipment["refNo"] = order.external_id
        params = {"includeDocs": "include", "docFormat": "PDF"}
        if self.acc.print_format:
            params["printFormat"] = self.acc.print_format
        r = self.client.post(self.url, params=params,
                             json={"profile": PROFILE, "shipments": [shipment]})
        try:
            body = r.json()
        except ValueError:
            raise DhlError(f"DHL antwortet mit HTTP {r.status_code}: {r.text[:300]}")
        items = body.get("items") or []
        item = items[0] if items else {}
        if r.status_code >= 300 or not item.get("shipmentNo"):
            msgs = [f"{v.get('property', '')}: {v.get('validationMessage', '')}".strip(": ")
                    for v in item.get("validationMessages", [])]
            detail = "; ".join(msgs) or (body.get("status") or {}).get("detail") \
                or body.get("detail") or r.text[:300]
            raise DhlError(f"DHL HTTP {r.status_code}: {detail}")
        return LabelResult(shipment_no=item["shipmentNo"],
                           pdf=base64.b64decode(item["label"]["b64"]))

    def cancel_label(self, shipment_no: str):
        if self.acc.api_key == "DEMO":
            return
        r = self.client.delete(self.url, params={"profile": PROFILE, "shipment": shipment_no})
        if r.status_code >= 300:
            raise DhlError(f"Storno fehlgeschlagen (HTTP {r.status_code}): {r.text[:300]}")


def tracking_url(shipment_no: str) -> str:
    return f"https://www.dhl.de/de/privatkunden/pakete-empfangen/verfolgen.html?piececode={shipment_no}"
