"""Gemeinsames Format, in das jede Schnittstelle ihre Bestellungen übersetzt."""
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class NItem:
    sku: str
    title: str
    quantity: int
    unit_price: float  # brutto pro Stück
    external_item_id: str = ""  # Positions-ID beim Marktplatz (für Versandmeldung)


@dataclass
class NOrder:
    external_id: str
    order_date: datetime
    channel_status: str
    total: float
    currency: str = "EUR"
    buyer_name: str = ""
    buyer_email: str = ""
    ship_name: str = ""
    ship_company: str = ""
    ship_street: str = ""
    ship_street2: str = ""
    ship_zip: str = ""
    ship_city: str = ""
    ship_country: str = "DE"
    ship_phone: str = ""
    is_prime: bool = False
    fulfilled_by_channel: bool = False
    cancelled: bool = False
    shipped: bool = False  # beim Marktplatz bereits als versendet markiert (z. B. durch Billbee)
    in_store: bool = False  # Verkauf im Laden (Kasse/POS): kein Versand nötig
    items: list[NItem] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


@dataclass
class NListing:
    """Ein Angebot so, wie der Kanal es liefert."""
    external_id: str
    sku: str
    content: dict                      # {title, bullets[], description, keywords, images[{url, alt, id}]}
    skus: list[str] = field(default_factory=list)
    product_type: str = ""
    asin: str = ""
    status: str = ""
    price: float | None = None
    raw: dict = field(default_factory=dict)


CAPABILITY_LABELS = {
    "orders": "Bestellungen abrufen",
    "shipment": "Versand melden",
    "invoice_upload": "Rechnung hochladen",
    "listings_read": "Angebote/Inhalte abrufen",
    "listings_write": "Inhalte ändern",
    "stock": "Bestand melden",
}


class Connector:
    """Basis für jeden Marktplatz/Shop. Ein neuer Kanal = eine neue Datei in diesem Ordner
    mit einer Klasse, die von Connector erbt und `channel` setzt (siehe _vorlage.py).
    Was der Kanal kann, ergibt sich automatisch aus den Methoden, die er überschreibt."""
    channel = "base"
    title = ""                      # Anzeigename, z. B. "Amazon"
    content_fields: set[str] = set()  # welche Inhaltsfelder geändert werden können
    image_alt: bool = False         # unterstützt Bildbeschreibungen (Alt-Texte)
    limits: dict = {}               # Zeichengrenzen, z. B. {"title": 200}
    # Eingabefelder für die Einstellungen-Seite: (Name, Beschriftung, Art text|secret)
    fields: list = []
    help: str = ""                  # Kurzanleitung, wo es die Zugangsdaten gibt (HTML erlaubt)

    def __init__(self, credentials: dict):
        self.cred = credentials

    @classmethod
    def capabilities(cls) -> list[str]:
        caps = []
        for name, method in [("orders", "fetch_orders"), ("shipment", "report_shipment"),
                             ("invoice_upload", "upload_invoice"), ("listings_read", "fetch_listings"),
                             ("listings_write", "push_listing"), ("stock", "push_stock")]:
            if getattr(cls, method, None) is not getattr(Connector, method, None):
                caps.append(name)
        return caps

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        """Alle Bestellungen, die seit `since` (UTC) neu sind oder sich geändert haben."""
        raise NotImplementedError

    def report_shipment(self, order, tracking_number: str, ship_date: datetime,
                        carrier: str, tracking_url: str, ship_from: dict) -> None:
        """Versand mit Trackingnummer an den Marktplatz melden. Fehler -> Exception."""
        raise NotImplementedError

    def upload_invoice(self, order, invoice_number, pdf: bytes, is_correction: bool, total: str, vat: str):
        raise NotImplementedError

    def fetch_listings(self, known_skus: list[str]) -> list[NListing]:
        """Alle eigenen Angebote mit Inhalten. known_skus: SKUs aus dem Lager als Hilfe."""
        raise NotImplementedError

    def push_listing(self, listing, new: dict, validate_only: bool = False) -> list[str]:
        """Geänderte Inhalte übertragen. Gibt Hinweise des Kanals zurück; bei Fehlern Exception.
        validate_only=True: nur prüfen lassen, nichts ändern (wenn der Kanal das kann)."""
        raise NotImplementedError


    def push_stock(self, quantities: dict[str, int], listings: dict) -> dict[str, str | None]:
        """Bestände melden. quantities: SKU -> Menge. listings: SKU -> Listing (falls bekannt).
        Rückgabe: SKU -> None (ok) oder Fehlertext."""
        raise NotImplementedError


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_dt(value: str) -> datetime:
    """ISO-Datum der Marktplätze -> naive UTC-Zeit für die Datenbank."""
    from datetime import timezone
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt
