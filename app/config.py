"""Liest config.yaml: Firmen, ihre Verkaufskonten und Zugangsdaten."""
import os
from dataclasses import dataclass, field

import yaml

CONFIG_PATH = os.environ.get("ERP_CONFIG", "config.yaml")


@dataclass
class AccountConfig:
    key: str            # eindeutiger Kurzname, z. B. "muster-amazon-1"
    company: str        # Firmen-Kurzname
    channel: str        # amazon | shopify | ebay | otto | demo
    name: str
    active: bool = True
    credentials: dict = field(default_factory=dict)
    dhl: str | None = None   # welches DHL-Konto für dieses Verkaufskonto (Standard)
    invoices: bool = True    # Rechnungen für dieses Konto erstellen (OTTO: aus)
    invoice_delivery: str = "keine"  # keine | email (an Kunden) | amazon_upload | shopify_upload | email+shopify_upload | kaufland_upload
    stock_sync: str = "aus"          # aus | vorschau | an
    stock_buffer: int = 0            # so viele Stück zurückhalten (Sicherheitspuffer)


@dataclass
class DhlAccountConfig:
    key: str
    company: str
    name: str
    api_key: str
    user: str
    password: str
    billing_numbers: dict      # Produkt -> Abrechnungsnummer (14-stellig)
    shipper: dict              # Absenderadresse
    sandbox: bool = False
    product_domestic: str = "V01PAK"
    product_international: str = "V53WPAK"
    default_weight_g: int = 500
    packaging_weight_g: int = 50
    print_format: str | None = None
    send_email: bool = False   # E-Mail an DHL für Paketankündigung (nur mit Einwilligung)
    return_receiver: str = "deu"  # Name des Retourenempfängers im DHL-Geschäftskundenportal


@dataclass
class CompanyConfig:
    key: str
    name: str
    address: list = field(default_factory=list)   # Zeilen für den Briefkopf der Bestellung
    email: str = ""                               # Antwortadresse für Lieferanten
    smtp: dict = field(default_factory=dict)      # Mailversand (Lieferanten, Rechnungen)
    invoice: dict = field(default_factory=dict)   # Rechnungsdaten (USt-IdNr., Fußzeile, OSS ...)
    datev: dict = field(default_factory=dict)     # Berater-/Mandantennummer, SKR, Konten


@dataclass
class ShopConfig:
    key: str
    company: str
    name: str
    domain: str = ""            # z. B. www.mein-shop.de (leer = nur Vorschau unter /shop/<key>/)
    color: str = "#1f5fa8"
    logo_url: str = ""
    email: str = ""             # Absender/Antwortadresse für Kundenmails
    order_prefix: str = "S-"
    shipping: dict = field(default_factory=lambda: {"DE": {"cost": 4.95, "free_from": 50.0}})
    payments: dict = field(default_factory=dict)   # {paypal: {...}, stripe: {...}, vorkasse: {...}}
    groups_menu: list = field(default_factory=list)  # Produktgruppen im Menü (leer = alle)
    delivery_time: str = "1–3 Werktage"           # Lieferzeit (Pflichtangabe vor der Bestellung)
    packs: dict = field(default_factory=lambda: {"1": 0, "3": 5, "5": 10, "10": 15})  # Pack-Größe -> Rabatt in %
    google_verification: str = ""                  # Search-Console-Code (Meta-Tag „content“)
    google_category: str = "209"                   # Google-Produktkategorie (209 = Socken)


@dataclass
class Config:
    companies: list[CompanyConfig]
    accounts: list[AccountConfig]
    dhl_accounts: list[DhlAccountConfig]
    web_user: str
    web_password: str
    app_name: str = "Händler-ERP"
    shops: list = field(default_factory=list)
    demo: bool = False
    public_url: str = ""          # öffentliche Adresse, z. B. https://erp.ihre-domain.de (für Sendungsverfolgung)
    secret: str = ""              # geheimer Schlüssel für Sendungs-Links
    sync_interval_minutes: int = 10
    invoice_on_label: bool = False      # Rechnung automatisch beim Erstellen des Labels
    invoice_auto_deliver: bool = False  # Rechnung danach automatisch zustellen (E-Mail/Amazon)
    initial_days: int = 14
    delete_pii_days: dict = field(default_factory=dict)  # Kanal -> Tage nach Versand (leer = nie)
    two_factor: bool = True             # Anmeldung zusätzlich mit Code aus der Authenticator-App


def load_config(path: str = CONFIG_PATH) -> Config:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    companies = [CompanyConfig(key=c["key"], name=c["name"], address=c.get("address", []),
                               email=c.get("email", ""), smtp=c.get("smtp", {}),
                               invoice=c.get("invoice", {}), datev=c.get("datev", {}))
                 for c in data["companies"]]
    accounts, dhl_accounts, shops = [], [], []
    for c in data["companies"]:
        for sh in c.get("shops", []):
            shops.append(ShopConfig(company=c["key"], **sh))
            # jeder Shop ist zugleich ein Verkaufskonto -> Versand, Rechnung, Buchhaltung wie gewohnt
            accounts.append(AccountConfig(key=sh["key"], company=c["key"], channel="shop", name=sh["name"],
                                          invoices=True, invoice_delivery="email",
                                          dhl=sh.get("dhl"), stock_sync="aus"))
        for d in c.get("dhl", []):
            dhl_accounts.append(DhlAccountConfig(company=c["key"], **d))
        for a in c.get("accounts", []):
            accounts.append(AccountConfig(
                key=a["key"], company=c["key"], channel=a["channel"],
                name=a.get("name", a["key"]), active=a.get("active", True),
                credentials=a.get("credentials", {}), dhl=a.get("dhl"),
                invoices=a.get("invoices", a["channel"] not in ("otto", "billbee", "aboutyou", "jtlwawi")) and a["channel"] != "billbee",
                stock_sync=str(a.get("stock_sync", "aus")).lower(),
                stock_buffer=int(a.get("stock_buffer", 0)),
                invoice_delivery=a.get("invoice_delivery",
                                       {"amazon": "amazon_upload", "kaufland": "kaufland_upload", "otto": "keine", "temu": "keine",
                                        "aboutyou": "keine", "jtlwawi": "keine"}.get(a["channel"], "email")),
            ))
    keys = [a.key for a in accounts] + [d.key for d in dhl_accounts]
    dupes = {k for k in keys if keys.count(k) > 1}
    if dupes:
        raise ValueError(f"Konto-Kurznamen doppelt vergeben: {dupes}")
    web = data.get("web", {})
    return Config(
        companies=companies, accounts=accounts, dhl_accounts=dhl_accounts, shops=shops,
        web_user=web.get("user", "admin"), web_password=web["password"],
        app_name=data.get("app_name", "Händler-ERP"),
        demo=bool(data.get("demo", False)),
        public_url=str(data.get("public_url", "")).rstrip("/"),
        secret=str(data.get("secret") or web["password"]),
        sync_interval_minutes=data.get("sync_interval_minutes", 10),
        invoice_on_label=data.get("invoice_on_label", False),
        invoice_auto_deliver=data.get("invoice_auto_deliver", False),
        initial_days=data.get("initial_days", 14),
        delete_pii_days=data.get("kundendaten_loeschen_tage") or {},
        two_factor=bool(data.get("web", {}).get("two_factor", True)),
    )


def dhl_for_account(cfg: Config, account_key: str) -> DhlAccountConfig | None:
    """Standard-DHL-Konto für ein Verkaufskonto: eingetragenes oder erstes der Firma."""
    acc = next((a for a in cfg.accounts if a.key == account_key), None)
    if acc and acc.dhl:
        return next((d for d in cfg.dhl_accounts if d.key == acc.dhl), None)
    company = acc.company if acc else None
    return next((d for d in cfg.dhl_accounts if d.company == company), None)
