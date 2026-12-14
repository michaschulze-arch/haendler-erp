"""Sicherheitsfunktionen: Schutz vor CSRF, Passwort-Raten, Schutz-Header, HTML-Filter."""
import re
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

PUBLIC_POST = re.compile(r"^/(sendung|ebay/konto-loeschung|shop/[^/]+/(warenkorb|kasse))$")
_fails: dict[str, deque] = defaultdict(deque)
OWN_HOSTS: set[str] = set()  # eigene Domains (aus der Konfiguration), siehe main.py
MAX_FAILS, WINDOW = 10, 15 * 60


def client_ip(request) -> str:
    """Echte Besucher-IP, auch hinter dem Plesk-/nginx-Proxy."""
    peer = request.client.host if request.client else ""
    if peer.startswith(("127.", "10.", "172.", "192.168.")) or peer in ("::1", "testclient"):
        fwd = request.headers.get("x-real-ip") or (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if fwd:
            return fwd
    return peer or "?"


def login_blocked(ip: str) -> bool:
    q, now = _fails[ip], time.time()
    while q and q[0] < now - WINDOW:
        q.popleft()
    return len(q) >= MAX_FAILS


def login_failed(ip: str):
    _fails[ip].append(time.time())


def login_ok(ip: str):
    _fails.pop(ip, None)


def same_origin(request) -> bool:
    """Formular-Absendungen in der Verwaltung nur von der eigenen Seite (Schutz gegen CSRF)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return True
    if PUBLIC_POST.match(request.scope.get("path", "")) or request.scope.get("shop_host"):
        return True
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip().lower()
    src = request.headers.get("origin") or request.headers.get("referer")
    if not src:
        return False
    origin = urlparse(src).netloc.lower()
    return origin == host or origin in OWN_HOSTS


def security_headers(response, admin: bool):
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    h.setdefault("X-Frame-Options", "DENY" if admin else "SAMEORIGIN")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if admin:
        h.setdefault("Cache-Control", "no-store")


_DANGEROUS_TAGS = re.compile(r"<\s*(script|style|iframe|object|embed|form|input|button|link|meta|base)\b[^>]*>.*?<\s*/\s*\1\s*>"
                             r"|<\s*(script|style|iframe|object|embed|form|input|button|link|meta|base)\b[^>]*/?>", re.I | re.S)
_EVENT_ATTR = re.compile(r"\s+on[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
_JS_URL = re.compile(r"(href|src)\s*=\s*([\"']?)\s*(javascript|vbscript|data):[^\"'\s>]*\2", re.I)


def clean_html(html: str) -> str:
    """Produkt- und Seitentexte: Formatierung erlauben, aktive Inhalte (Skripte usw.) entfernen."""
    if not html:
        return ""
    prev = None
    while prev != html:  # mehrfach, falls verschachtelt
        prev = html
        html = _DANGEROUS_TAGS.sub("", html)
    html = _EVENT_ATTR.sub("", html)
    return _JS_URL.sub(r'\1="#"', html)
