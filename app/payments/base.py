from dataclasses import dataclass


@dataclass
class PaymentResult:
    redirect_url: str = ""   # Kunde wird zum Anbieter weitergeleitet
    reference: str = ""      # Zahlungs-ID beim Anbieter
    paid: bool = False       # sofort bezahlt?
    pending: bool = False    # Zahlung offen (z. B. Vorkasse)


class PaymentProvider:
    key = ""                 # Kurzname in config.yaml
    title = ""               # Anzeige im Checkout
    description = ""         # kurzer Hinweis im Checkout

    def __init__(self, settings: dict):
        self.s = settings

    def start(self, order, return_url: str, cancel_url: str, shop_name: str) -> PaymentResult:
        """Zahlung beginnen. order: Order mit items, total, external_id, buyer_email."""
        raise NotImplementedError

    def confirm(self, order, params: dict) -> bool:
        """Nach Rückkehr vom Anbieter: ist bezahlt? params = Query-Parameter der Rückkehr-URL."""
        raise NotImplementedError

    def check(self, order) -> bool:
        """Späterer Abgleich offener Zahlungen (z. B. Browser geschlossen)."""
        return False
