"""Kanal „eigener Shop“: Bestellungen entstehen direkt in der Software (siehe app/shop.py),
deshalb gibt es nichts abzurufen. Versandmeldung = Versand-E-Mail an den Kunden (app/shop.py)."""
from .base import Connector


class ShopConnector(Connector):
    channel = "shop"
    title = "Eigener Shop"

    def fetch_orders(self, since):
        return []
