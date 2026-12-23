"""Stripe Checkout: Karte, Apple Pay, Google Pay, Klarna, SEPA ... (Auswahl im Stripe-Dashboard).
Einstellungen: secret_key (sk_live_... oder sk_test_...)."""
import httpx

from .base import PaymentProvider, PaymentResult

API = "https://api.stripe.com/v1"


class Stripe(PaymentProvider):
    key = "stripe"
    title = "Kreditkarte, Apple Pay, Google Pay, Klarna"
    description = "Sicher bezahlen über Stripe."

    def _c(self):
        return httpx.Client(timeout=30, auth=(self.s["secret_key"], ""))

    def start(self, order, return_url, cancel_url, shop_name):
        data = {"mode": "payment", "success_url": return_url + ("&" if "?" in return_url else "?")
                + "session_id={CHECKOUT_SESSION_ID}", "cancel_url": cancel_url,
                "client_reference_id": order.external_id, "metadata[order]": order.external_id,
                "locale": "de"}
        if order.buyer_email:
            data["customer_email"] = order.buyer_email
        lines = [(i.title, i.unit_price, i.quantity) for i in order.items]
        shipping = round(float(order.total) - sum(float(p) * q for _, p, q in lines), 2)
        if shipping > 0:
            lines.append(("Versand", shipping, 1))
        for n, (title, price, qty) in enumerate(lines):
            data[f"line_items[{n}][price_data][currency]"] = "eur"
            data[f"line_items[{n}][price_data][product_data][name]"] = title[:250]
            data[f"line_items[{n}][price_data][unit_amount]"] = str(int(round(float(price) * 100)))
            data[f"line_items[{n}][quantity]"] = str(qty)
        with self._c() as c:
            r = c.post(f"{API}/checkout/sessions", data=data,
                       headers={"Idempotency-Key": f"order-{order.external_id}"})
            if r.status_code >= 300:
                raise RuntimeError(f"Stripe: HTTP {r.status_code} {r.text[:300]}")
            s = r.json()
            return PaymentResult(redirect_url=s["url"], reference=s["id"])

    def _paid(self, ref) -> bool:
        with self._c() as c:
            r = c.get(f"{API}/checkout/sessions/{ref}")
            return r.status_code == 200 and r.json().get("payment_status") == "paid"

    def refund(self, order) -> str:
        with self._c() as c:
            g = c.get(f"{API}/checkout/sessions/{order.payment_ref}")
            g.raise_for_status()
            r = c.post(f"{API}/refunds", data={"payment_intent": g.json()["payment_intent"]},
                       headers={"Idempotency-Key": f"refund-{order.id}-{order.payment_ref}"})
            if r.status_code >= 300 or r.json().get("status") not in ("succeeded", "pending"):
                raise RuntimeError(f"Stripe-Erstattung: HTTP {r.status_code} {r.text[:300]}")
            return r.json()["id"]

    def confirm(self, order, params):
        ref = params.get("session_id") or order.payment_ref
        return bool(ref) and ref == order.payment_ref and self._paid(ref)

    def check(self, order):
        return bool(order.payment_ref) and self._paid(order.payment_ref)
