"""Öffentliche Sendungsverfolgung für Endkunden (ohne Anmeldung).

Zugang nur mit Bestellnummer + PLZ oder mit einem signierten Direktlink – so kann niemand
fremde Bestellungen durchprobieren. Seiten mit Bestelldaten sind für Suchmaschinen gesperrt
(noindex); die Startseite mit dem Formular ist öffentlich.
"""
import hashlib
import hmac
import time
from collections import defaultdict, deque

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from .models import Order

_hits: dict[str, deque] = defaultdict(deque)


def token(secret: str, order_id: int) -> str:
    sig = hmac.new(secret.encode(), f"sendung:{order_id}".encode(), hashlib.sha256).hexdigest()[:20]
    return f"{order_id}-{sig}"


def order_from_token(s, secret: str, tok: str):
    try:
        oid = int(tok.split("-", 1)[0])
    except ValueError:
        return None
    if not hmac.compare_digest(token(secret, oid), tok):
        return None
    return s.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                    .where(Order.id == oid))


def lookup(s, number: str, zip_code: str):
    number, zip_code = number.strip(), zip_code.strip().replace(" ", "")
    if not number or not zip_code:
        return None
    return s.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                    .where(func.lower(Order.external_id) == number.lower(),
                           func.replace(Order.ship_zip, " ", "") == zip_code))


def allowed(ip: str, limit: int = 20, window: int = 600) -> bool:
    """Höchstens `limit` Abfragen je IP in `window` Sekunden."""
    now, q = time.time(), _hits[ip]
    while q and q[0] < now - window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def steps(o) -> list[dict]:
    done = {"neu": 1, "label_erstellt": 2, "versendet": 3, "laden": 3, "fba": 2}.get(o.status, 1)
    return [{"label": "Bestellung eingegangen", "done": done >= 1},
            {"label": "Wird verpackt", "done": done >= 2},
            {"label": "An DHL übergeben", "done": done >= 3}]
