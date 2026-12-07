"""Testkonto mit erfundenen Bestellungen, um die Oberfläche ohne echte Zugänge auszuprobieren."""
import random
from datetime import datetime, timedelta

from .base import Connector, NItem, NListing, NOrder

NAMES = ["Anna Müller", "Peter Schmidt", "Julia Becker", "Thomas Wagner", "Sabine Hoffmann"]
SKUS = [("TEST-SOCKE-SW-43", "Testartikel Socken 5er, schwarz, 43-46", 19.95),
        ("TEST-SPORT-39", "Testartikel Sportsocken 6er, 39-42", 16.90),
        ("TEST-WOLLE-43", "Testartikel Wollsocken 3er, 43-46", 24.50)]


class DemoConnector(Connector):
    channel = "demo"
    title = "Testkonto"
    content_fields = {"title", "bullets", "description", "keywords", "images"}
    image_alt = True
    limits = {"title": 200, "bullet": 500, "bullets": 5}

    def fetch_orders(self, since: datetime) -> list[NOrder]:
        rnd = random.Random(self.cred.get("seed", 1))
        out = []
        for i in range(int(self.cred.get("count", 8))):
            sku, title, price = rnd.choice(SKUS)
            qty = rnd.randint(1, 3)
            name = rnd.choice(NAMES)
            out.append(NOrder(
                external_id=f"DEMO-{self.cred.get('seed', 1)}-{i:04d}",
                order_date=datetime.utcnow() - timedelta(hours=rnd.randint(1, 72)),
                channel_status="Unshipped", total=round(price * qty, 2),
                buyer_name=name, ship_name=name, ship_street=f"Musterstraße {rnd.randint(1, 99)}",
                ship_zip=f"{rnd.randint(10000, 99999)}", ship_city="Musterstadt",
                items=[NItem(sku=sku, title=title, quantity=qty, unit_price=price)],
            ))
        return out

    def report_shipment(self, order, tracking_number, ship_date, carrier, tracking_url, ship_from):
        return None  # Testkonto: Meldung gilt sofort als erfolgreich

    def fetch_listings(self, known_skus):
        return [NListing(external_id=sku, sku=sku, skus=[sku], product_type="SOCKS", status="BUYABLE",
                         price=price, content={"title": title, "bullets": ["Weiche Baumwolle", "Ohne Gummidruck"],
                                               "description": "Testbeschreibung", "keywords": "socken",
                                               "images": [{"url": "https://example.com/bild.jpg", "alt": "", "id": "1"}]})
                for sku, title, price in SKUS]

    def push_listing(self, listing, new, validate_only=False):
        if len(new.get("title", "")) < 10:
            raise RuntimeError("Titel zu kurz (Testregel)")
        return ["Test: geprüft" if validate_only else "Test: übertragen"]

    def push_stock(self, quantities, listings):
        return {sku: None for sku in quantities}
