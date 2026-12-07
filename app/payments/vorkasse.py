from .base import PaymentProvider, PaymentResult


class Vorkasse(PaymentProvider):
    """Überweisung vorab. Einstellungen: holder, iban, bic, bank."""
    key = "vorkasse"
    title = "Vorkasse (Überweisung)"
    description = "Sie überweisen nach der Bestellung, wir versenden nach Zahlungseingang."

    def start(self, order, return_url, cancel_url, shop_name):
        return PaymentResult(reference=order.external_id, pending=True)

    def confirm(self, order, params):
        return False

    def bank_text(self, order) -> str:
        s = self.s
        return (f"Kontoinhaber: {s.get('holder', '')}\nIBAN: {s.get('iban', '')}\nBIC: {s.get('bic', '')}\n"
                f"Bank: {s.get('bank', '')}\nBetrag: {float(order.total):.2f} €\nVerwendungszweck: {order.external_id}")
