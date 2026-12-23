"""Anmeldung mit Passwort und zweitem Faktor (TOTP nach RFC 6238, z. B. Google/Microsoft Authenticator)."""
import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

from itsdangerous import BadData, URLSafeTimedSerializer

from . import settings as einst

COOKIE, PENDING = "erp_sitzung", "erp_schritt2"
SESSION_AGE, PENDING_AGE = 12 * 3600, 600


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret)
    mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def match_step(secret: str, code: str, after: int = 0, now: float | None = None) -> int | None:
    """Zeitschritt, zu dem der Code passt (±30 s Uhrabweichung). Ein Code gilt nur einmal."""
    step = int((now or time.time()) // 30)
    for s in (step - 1, step, step + 1):
        if s > after and hmac.compare_digest(totp(secret, s), code):
            return s
    return None


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def qr_svg(secret: str, user: str, app_name: str) -> str:
    from reportlab.graphics import renderSVG
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing
    uri = f"otpauth://totp/{quote(app_name)}:{quote(user)}?secret={secret}&issuer={quote(app_name)}"
    w = QrCodeWidget(uri)
    x0, y0, x1, y1 = w.getBounds()
    d = Drawing(220, 220, transform=[220 / (x1 - x0), 0, 0, 220 / (y1 - y0), 0, 0])
    d.add(w)
    out = renderSVG.drawToString(d)
    return out[out.index("<svg"):]


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def recovery_codes() -> tuple[list[str], list[str]]:
    plain = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(8)]
    return plain, [_code_hash(c) for c in plain]


def state(cfg, s, user: str) -> dict:
    return einst.get(cfg, s, f"2fa:{user}") or {}


def save(cfg, s, user: str, data: dict):
    einst.put(cfg, s, f"2fa:{user}", data)


def reset(s, user: str):
    """Zweiten Faktor entfernen; beim nächsten Anmelden wird er neu eingerichtet. Meldet alle Geräte ab."""
    einst.delete(s, f"2fa:{user}")


def verify(cfg, s, user: str, code: str) -> bool:
    """Code aus der App oder ein Ersatzcode (jeder nur einmal)."""
    data, code = state(cfg, s, user), code.strip().lower().replace(" ", "")
    if not data.get("secret"):
        return False
    step = match_step(data["secret"], code, data.get("last_step", 0))
    if step:
        data["last_step"] = step
    elif _code_hash(code) in data.get("recovery", []):
        data["recovery"].remove(_code_hash(code))
    else:
        return False
    save(cfg, s, user, data)
    return True


def sign(cfg, salt: str, data: dict) -> str:
    return URLSafeTimedSerializer(cfg.secret, salt=salt).dumps(data)


def unsign(cfg, salt: str, value: str, max_age: int) -> dict | None:
    try:
        return URLSafeTimedSerializer(cfg.secret, salt=salt).loads(value or "", max_age=max_age)
    except BadData:
        return None
