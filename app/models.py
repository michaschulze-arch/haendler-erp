"""Datenbankmodell. Jede Zeile gehört zu genau einer Firma (Mandant)."""
from datetime import datetime

from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Integer, Numeric,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Company(Base):
    """Eine Firma (Mandant). Mehrere Firmen in einer Installation möglich."""
    __tablename__ = "companies"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(50), unique=True)  # Kurzname, z. B. "muster"
    name: Mapped[str] = mapped_column(String(200))


class SyncState(Base):
    """Stand des letzten Abrufs pro Verkaufskonto."""
    __tablename__ = "sync_state"
    account_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    last_sync: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_count: Mapped[int] = mapped_column(Integer, default=0)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (UniqueConstraint("account_key", "external_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    account_key: Mapped[str] = mapped_column(String(100), index=True)  # welches Konto
    channel: Mapped[str] = mapped_column(String(30), index=True)  # amazon, ebay, otto, shopify
    external_id: Mapped[str] = mapped_column(String(100))  # Bestellnummer beim Marktplatz
    order_date: Mapped[datetime] = mapped_column(DateTime, index=True)
    channel_status: Mapped[str] = mapped_column(String(50), default="")  # Status beim Marktplatz
    # interner Status: neu -> label_erstellt -> versendet / storniert
    status: Mapped[str] = mapped_column(String(30), default="neu", index=True)

    buyer_name: Mapped[str] = mapped_column(String(200), default="")
    buyer_email: Mapped[str] = mapped_column(String(200), default="")
    ship_name: Mapped[str] = mapped_column(String(200), default="")
    ship_company: Mapped[str] = mapped_column(String(200), default="")
    ship_street: Mapped[str] = mapped_column(String(200), default="")
    ship_street2: Mapped[str] = mapped_column(String(200), default="")
    ship_zip: Mapped[str] = mapped_column(String(20), default="")
    ship_city: Mapped[str] = mapped_column(String(100), default="")
    ship_country: Mapped[str] = mapped_column(String(2), default="DE")
    ship_phone: Mapped[str] = mapped_column(String(50), default="")

    total: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    is_prime: Mapped[bool] = mapped_column(Boolean, default=False)
    fulfilled_by_channel: Mapped[bool] = mapped_column(Boolean, default=False)  # z. B. FBA

    tracking_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    tracking_reported: Mapped[bool] = mapped_column(Boolean, default=False)
    dhl_account: Mapped[str | None] = mapped_column(String(100), nullable=True)
    dhl_product: Mapped[str | None] = mapped_column(String(20), nullable=True)
    label_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    label_created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    invoice_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    invoice_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    anonymised_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # Kundendaten gelöscht
    stock_booked: Mapped[bool] = mapped_column(Boolean, default=False)  # Ware schon abgebucht
    payment_method: Mapped[str] = mapped_column(String(30), default="")   # paypal, stripe, vorkasse ...
    payment_ref: Mapped[str] = mapped_column(String(200), default="")
    packed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # an der Packstation fertig
    packed_by: Mapped[str] = mapped_column(String(100), default="")
    tags: Mapped[str] = mapped_column(String(300), default="")  # Merkmale, z. B. „Eilig, Geschenk“ (Regeln)
    note: Mapped[str] = mapped_column(Text, default="")  # interne Notiz

    raw: Mapped[dict] = mapped_column(JSON, default=dict)  # Originaldaten zur Sicherheit
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow,
                                                 onupdate=datetime.utcnow)

    company: Mapped[Company] = relationship()
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order",
                                                    cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    sku: Mapped[str] = mapped_column(String(100), default="", index=True)
    external_item_id: Mapped[str] = mapped_column(String(500), default="")  # Positions-ID beim Marktplatz
    title: Mapped[str] = mapped_column(String(500), default="")
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_price: Mapped[float] = mapped_column(Numeric(12, 2), default=0)  # brutto
    order: Mapped[Order] = relationship(back_populates="items")


class Supplier(Base):
    """Lieferant (Hersteller, Großhändler ...)."""
    __tablename__ = "suppliers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(200), default="")
    contact: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    lead_time_days: Mapped[int] = mapped_column(Integer, default=30)


class Product(Base):
    """Artikel im Lager. SKU ist pro Firma eindeutig."""
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("company_id", "sku"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    sku: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(500), default="")
    ean: Mapped[str] = mapped_column(String(20), default="")
    brand: Mapped[str] = mapped_column(String(100), default="")
    stock: Mapped[int] = mapped_column(Integer, default=0)
    min_stock: Mapped[int] = mapped_column(Integer, default=0)  # Mindestbestand
    reorder_qty: Mapped[int] = mapped_column(Integer, default=0)  # Nachbestellmenge
    weight_g: Mapped[int] = mapped_column(Integer, default=0)  # Versandgewicht pro Stück
    location: Mapped[str] = mapped_column(String(50), default="")  # Lagerplatz (für die Pickliste)
    content: Mapped[dict] = mapped_column(JSON, default=dict)  # Stamm-Inhalt für alle Kanäle
    compliance: Mapped[dict] = mapped_column(JSON, default=dict, nullable=True)  # GPSR, Material, Zoll
    # Nur Artikel mit gepflegtem Bestand werden an die Kanäle gemeldet (Schutz vor "0"-Meldungen)
    sync_stock: Mapped[bool] = mapped_column(Boolean, default=False)
    # Eigener Shop
    price: Mapped[float] = mapped_column(Numeric(12, 2), default=0)        # Verkaufspreis brutto
    shop_visible: Mapped[bool] = mapped_column(Boolean, default=False)
    slug: Mapped[str] = mapped_column(String(200), default="", index=True)  # URL-Name, z. B. business-socken
    parent_sku: Mapped[str] = mapped_column(String(100), default="", index=True)  # Varianten-Gruppe
    variant_label: Mapped[str] = mapped_column(String(100), default="")     # z. B. "43-46"
    group: Mapped[str] = mapped_column(String(100), default="", index=True)  # Produktgruppe
    supplier_sku: Mapped[str] = mapped_column(String(100), default="")  # Artikelnr. beim Lieferanten
    purchase_price: Mapped[float] = mapped_column(Numeric(12, 4), default=0)  # EK netto
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"), nullable=True)
    supplier: Mapped[Supplier | None] = relationship()


class PurchaseOrder(Base):
    """Bestellung an einen Lieferanten. Wird NIE automatisch versendet."""
    __tablename__ = "purchase_orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    # entwurf -> gesendet -> teilgeliefert -> geliefert  (oder storniert)
    status: Mapped[str] = mapped_column(String(20), default="entwurf", index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_to: Mapped[str] = mapped_column(String(300), default="")
    auto: Mapped[bool] = mapped_column(Boolean, default=False)  # vom System vorbereitet, noch unberührt
    company: Mapped[Company] = relationship()
    supplier: Mapped[Supplier] = relationship()
    items: Mapped[list["PurchaseOrderItem"]] = relationship(back_populates="po",
                                                            cascade="all, delete-orphan")


class PurchaseOrderItem(Base):
    __tablename__ = "purchase_order_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True)
    sku: Mapped[str] = mapped_column(String(100))
    name: Mapped[str] = mapped_column(String(500), default="")
    ean: Mapped[str] = mapped_column(String(20), default="")
    supplier_sku: Mapped[str] = mapped_column(String(100), default="")
    unit_price: Mapped[float] = mapped_column(Numeric(12, 4), default=0)
    qty_ordered: Mapped[int] = mapped_column(Integer, default=0)
    qty_received: Mapped[int] = mapped_column(Integer, default=0)
    po: Mapped[PurchaseOrder] = relationship(back_populates="items")


class StockMovement(Base):
    """Lagerjournal: jede Bestandsänderung."""
    __tablename__ = "stock_movements"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    sku: Mapped[str] = mapped_column(String(100), index=True)
    qty: Mapped[int] = mapped_column(Integer)
    stock_after: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(50))
    ref: Mapped[str] = mapped_column(String(200), default="")


class ActivityLog(Base):
    """Wer hat wann was getan."""
    __tablename__ = "activity_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    user: Mapped[str] = mapped_column(String(80), index=True)
    action: Mapped[str] = mapped_column(String(100))
    path: Mapped[str] = mapped_column(String(200), default="")
    ip: Mapped[str] = mapped_column(String(60), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)


class InvoiceCounter(Base):
    """Fortlaufende Rechnungsnummern pro Firma und Jahr (lückenlos)."""
    __tablename__ = "invoice_counters"
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), primary_key=True)
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    last: Mapped[int] = mapped_column(Integer, default=0)


class Invoice(Base):
    """Ausgestellte Rechnung oder Rechnungskorrektur. Wird nach dem Erstellen nie geändert
    (außer Versandvermerken). Korrekturen nur über eine neue Rechnungskorrektur."""
    __tablename__ = "invoices"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), nullable=True, index=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    kind: Mapped[str] = mapped_column(String(20), default="rechnung")  # rechnung | korrektur
    corrects_id: Mapped[int | None] = mapped_column(ForeignKey("invoices.id"), nullable=True)
    invoice_date: Mapped[datetime] = mapped_column(DateTime)
    service_date: Mapped[datetime] = mapped_column(DateTime)
    customer: Mapped[dict] = mapped_column(JSON)   # Anschrift zum Zeitpunkt der Rechnung
    lines: Mapped[list] = mapped_column(JSON)      # Positionen inkl. Steuer
    taxes: Mapped[list] = mapped_column(JSON)      # je Steuersatz: Netto, Steuer
    net: Mapped[float] = mapped_column(Numeric(12, 2))
    tax: Mapped[float] = mapped_column(Numeric(12, 2))
    gross: Mapped[float] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    tax_note: Mapped[str] = mapped_column(String(300), default="")
    pdf_path: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # Amazon / Shopify
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    company: Mapped[Company] = relationship()


class Listing(Base):
    """Ein Angebot auf einem Kanal (Amazon-SKU, Shopify-Produkt, eBay-Artikel ...).
    live  = so wie es zuletzt beim Kanal abgerufen wurde
    draft = Ihre geplante Änderung (wird erst nach Bestätigung übertragen)
    Inhalt jeweils: {title, bullets[], description, keywords, images[{url, alt, id}]}"""
    __tablename__ = "listings"
    __table_args__ = (UniqueConstraint("account_key", "external_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), index=True)
    account_key: Mapped[str] = mapped_column(String(100), index=True)
    channel: Mapped[str] = mapped_column(String(30), index=True)
    external_id: Mapped[str] = mapped_column(String(200))   # ASIN-SKU, Shopify-Produkt-ID ...
    sku: Mapped[str] = mapped_column(String(100), default="", index=True)  # Haupt-SKU
    skus: Mapped[list] = mapped_column(JSON, default=list)  # alle Varianten-SKUs
    product_type: Mapped[str] = mapped_column(String(100), default="")
    asin: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(50), default="")
    price: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    live: Mapped[dict] = mapped_column(JSON, default=dict)
    draft: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    issues: Mapped[list] = mapped_column(JSON, default=list)  # Meldungen des Kanals
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    last_pulled: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_pushed: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class StockSyncState(Base):
    """Zuletzt an ein Konto gemeldeter Bestand je SKU – es wird nur bei Änderungen gesendet."""
    __tablename__ = "stock_sync_state"
    account_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    sku: Mapped[str] = mapped_column(String(100), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer)
    pushed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ShopPage(Base):
    """Seiten und Texte eines Shops (Impressum, AGB, Startseite ...), im Admin bearbeitbar."""
    __tablename__ = "shop_pages"
    shop_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    slug: Mapped[str] = mapped_column(String(100), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(Text, default="")


class EbayKontoloeschung(Base):
    """Von eBay gemeldete Kontolöschung eines Käufers (Marketplace Account Deletion)."""
    __tablename__ = "ebay_kontoloeschungen"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    user_id: Mapped[str] = mapped_column(String(100), default="")
    username: Mapped[str] = mapped_column(String(100), default="")


class Rule(Base):
    """Automatik-Regel wie in Billbee: Wenn Bedingungen zutreffen, dann Aktionen ausführen (bei neuen Bestellungen)."""
    __tablename__ = "rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    company_key: Mapped[str] = mapped_column(String(100), default="")  # leer = alle Firmen
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=100)
    match_all: Mapped[bool] = mapped_column(Boolean, default=True)  # alle Bedingungen (UND) oder eine (ODER)
    conditions: Mapped[list] = mapped_column(JSON, default=list)  # [{"field","op","value"}]
    actions: Mapped[list] = mapped_column(JSON, default=list)  # [{"action","value"}]
    stop: Mapped[bool] = mapped_column(Boolean, default=False)  # danach keine weiteren Regeln
    hits: Mapped[int] = mapped_column(Integer, default=0)


class Return(Base):
    """Retoure: welche Artikel kamen zurück, Zustand, Erstattung."""
    __tablename__ = "returns"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    status: Mapped[str] = mapped_column(String(30), default="angemeldet")  # angemeldet, eingegangen, erstattet, abgelehnt
    reason: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    items: Mapped[list] = mapped_column(JSON, default=list)  # [{"sku","title","qty","restock":bool}]
    refund_amount: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    restocked: Mapped[bool] = mapped_column(Boolean, default=False)
    correction_invoice_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order: Mapped[Order] = relationship()


class MailTemplate(Base):
    """Vorlage für Kunden-Mails (je Firma), mit Platzhaltern wie {name} {bestellnummer} {tracking_link}."""
    __tablename__ = "mail_templates"
    company_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    auto: Mapped[bool] = mapped_column(Boolean, default=False)  # automatisch beim Ereignis senden


class MailLog(Base):
    """Welche Mail ging wann an wen (zur Bestellung)."""
    __tablename__ = "mail_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(Integer, index=True)
    template: Mapped[str] = mapped_column(String(50), default="")
    to: Mapped[str] = mapped_column(String(200), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    error: Mapped[str] = mapped_column(Text, default="")


class BillbeeArchive(Base):
    """Unveränderliches Archiv der Billbee-Bestellungen und -Rechnungen (Aufbewahrungspflicht nach dem Wechsel)."""
    __tablename__ = "billbee_archive"
    billbee_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    company_id: Mapped[int] = mapped_column(Integer, index=True)
    order_number: Mapped[str] = mapped_column(String(100), default="", index=True)
    order_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    platform: Mapped[str] = mapped_column(String(50), default="")
    shop: Mapped[str] = mapped_column(String(100), default="")
    customer: Mapped[str] = mapped_column(String(200), default="", index=True)
    total: Mapped[float] = mapped_column(Numeric(12, 2), default=0)
    currency: Mapped[str] = mapped_column(String(3), default="EUR")
    state: Mapped[int] = mapped_column(Integer, default=0)
    invoice_number: Mapped[str] = mapped_column(String(60), default="", index=True)
    invoice_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pdf_path: Mapped[str] = mapped_column(String(300), default="")
    pdf_sha256: Mapped[str] = mapped_column(String(64), default="")
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    archived_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SalesLine(Base):
    """Verkaufte Position (flach) für Auswertungen – aus dem Billbee-Archiv und den ERP-Bestellungen."""
    __tablename__ = "sales_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[int] = mapped_column(Integer, index=True)
    day: Mapped[datetime] = mapped_column(DateTime, index=True)
    source: Mapped[str] = mapped_column(String(10), default="erp")  # billbee | erp
    order_ref: Mapped[str] = mapped_column(String(100), default="", index=True)
    platform: Mapped[str] = mapped_column(String(50), default="")
    shop: Mapped[str] = mapped_column(String(100), default="")  # Billbee-Shopname bzw. Konto-Schlüssel
    sku: Mapped[str] = mapped_column(String(100), default="", index=True)
    ean: Mapped[str] = mapped_column(String(20), default="", index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)
    gross: Mapped[float] = mapped_column(Numeric(12, 2), default=0)


class InventoryCount(Base):
    """Laufende Inventur: gezählte Menge je Artikel, noch nicht gebucht."""
    __tablename__ = "inventory_counts"

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    expected: Mapped[int] = mapped_column(Integer, default=0)  # Bestand beim ersten Zählen
    counted: Mapped[int] = mapped_column(Integer, default=0)
