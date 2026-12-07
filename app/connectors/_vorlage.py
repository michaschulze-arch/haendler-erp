"""VORLAGE für einen neuen Marktplatz oder Shop (z. B. Kaufland, Zalando, WooCommerce).

So schließen Sie einen neuen Kanal an:
1. Diese Datei kopieren, z. B. nach kaufland.py (ohne _ am Anfang).
2. `channel` setzen (Kurzname, wird in config.yaml verwendet) und die Methoden ausfüllen,
   die der Kanal kann. Nicht benötigte Methoden einfach weglassen – die Software erkennt
   automatisch, was der Kanal kann, und zeigt nur passende Buttons.
3. In config.yaml ein Konto mit `channel: kaufland` und den Zugangsdaten eintragen.
4. Neu starten. Fertig – Datenbank und Oberfläche müssen nicht angepasst werden.
"""
from datetime import datetime

import httpx

from .base import Connector, NItem, NListing, NOrder, iso, parse_dt  # noqa: F401


class VorlageConnector(Connector):
    channel = "vorlage"              # <- Kurzname ändern, z. B. "kaufland"
    title = "Vorlage"
    content_fields = {"title", "description", "images"}  # was sich ändern lässt
    image_alt = False
    limits = {"title": 150}

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        # 1. Bestellungen seit `since` beim Kanal abfragen (self.cred enthält die Zugangsdaten)
        # 2. Jede Bestellung in NOrder übersetzen (Adresse, Positionen mit SKU, Summe ...)
        return []

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        # Trackingnummer an den Kanal melden; bei Fehlern eine Exception auslösen
        raise NotImplementedError

    def fetch_listings(self, known_skus):
        # Eigene Angebote mit Titel, Beschreibung, Bildern abrufen -> list[NListing]
        return []

    def push_listing(self, listing, new, validate_only=False):
        # Geänderte Felder aus `new` übertragen; Rückgabe: Hinweise als Text-Liste
        return []
