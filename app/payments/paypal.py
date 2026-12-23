"""PayPal Checkout (Orders API v2). Einstellungen: client_id, secret, sandbox (true/false)."""
import httpx

from .base import PaymentProvider, PaymentResult


class PayPal(PaymentProvider):
    key = "paypal"
    title = "PayPal"
    description = "Bezahlen mit PayPal – auch Lastschrift oder Kreditkarte über PayPal."

    @property
    def base(self):
        return "https://api-m.sandbox.paypal.com" if self.s.get("sandbox") else "https://api-m.paypal.com"

    def _token(self, c) -> str:
        r = c.post(f"{self.base}/v1/oauth2/token", auth=(self.s["client_id"], self.s["secret"]),
                   data={"grant_type": "client_credentials"})
        r.raise_for_status()
        return r.json()["access_token"]

    def start(self, order, return_url, cancel_url, shop_name):
        with httpx.Client(timeout=30) as c:
            h = {"Authorization": f"Bearer {self._token(c)}", "PayPal-Request-Id": f"order-{order.external_id}"}
            r = c.post(f"{self.base}/v2/checkout/orders", headers=h, json={
                "intent": "CAPTURE",
                "purchase_units": [{"reference_id": order.external_id, "invoice_id": order.external_id,
                                    "amount": {"currency_code": "EUR", "value": f"{float(order.total):.2f}"}}],
                "payment_source": {"paypal": {"experience_context": {
                    "brand_name": shop_name[:127], "user_action": "PAY_NOW", "shipping_preference": "NO_SHIPPING",
                    "return_url": return_url, "cancel_url": cancel_url, "locale": "de-DE"}}}})
            if r.status_code >= 300:
                raise RuntimeError(f"PayPal: HTTP {r.status_code} {r.text[:300]}")
            data = r.json()
            link = next(l["href"] for l in data["links"] if l["rel"] in ("payer-action", "approve"))
            return PaymentResult(redirect_url=link, reference=data["id"])

    def _capture(self, ref) -> bool:
        with httpx.Client(timeout=30) as c:
            h = {"Authorization": f"Bearer {self._token(c)}"}
            r = c.post(f"{self.base}/v2/checkout/orders/{ref}/capture", headers={**h, "Content-Type": "application/json"})
            if r.status_code in (200, 201):
                return r.json().get("status") == "COMPLETED"
            g = c.get(f"{self.base}/v2/checkout/orders/{ref}", headers=h)  # evtl. schon erfasst
            return g.status_code == 200 and g.json().get("status") == "COMPLETED"

    def refund(self, order) -> str:
        """Volle Erstattung der erfassten Zahlung. Die Request-Id verhindert doppeltes Erstatten."""
        with httpx.Client(timeout=30) as c:
            h = {"Authorization": f"Bearer {self._token(c)}"}
            g = c.get(f"{self.base}/v2/checkout/orders/{order.payment_ref}", headers=h)
            g.raise_for_status()
            capture = g.json()["purchase_units"][0]["payments"]["captures"][0]["id"]
            r = c.post(f"{self.base}/v2/payments/captures/{capture}/refund",
                       headers={**h, "PayPal-Request-Id": f"refund-{order.id}-{capture}",
                                "Content-Type": "application/json"}, json={})
            if r.status_code >= 300 or r.json().get("status") not in ("COMPLETED", "PENDING"):
                raise RuntimeError(f"PayPal-Erstattung: HTTP {r.status_code} {r.text[:300]}")
            return r.json()["id"]

    def confirm(self, order, params):
        ref = params.get("token") or order.payment_ref
        return bool(ref) and ref == order.payment_ref and self._capture(ref)

    def check(self, order):
        return bool(order.payment_ref) and self._capture(order.payment_ref)
