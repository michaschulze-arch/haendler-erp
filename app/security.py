"""Sicherheitsfunktionen: Schutz vor CSRF, Passwort-Raten, Schutz-Header, HTML-Filter."""
import re
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

import nh3

PUBLIC_POST = re.compile(r"^/(sendung|ebay/konto-loeschung|shop/[^/]+/(warenkorb|kasse))$")
_fails: dict[str, deque] = defaultdict(deque)
OWN_HOSTS: set[str] = set()  # eigene Domains (aus der Konfiguration), siehe main.py
MAX_FAILS, WINDOW = 10, 15 * 60


def client_ip(request) -> str:
    """Echte Besucher-IP, auch hinter dem Plesk-/nginx-Proxy."""
    peer = request.client.host if request.client else ""
    if peer.startswith(("127.", "10.", "172.", "192.168.")) or peer in ("::1", "testclient"):
        # Nur den letzten Eintrag hat unser Proxy selbst angehängt; alles davor kann der Besucher erfinden.
        fwd = (request.headers.get("x-forwarded-for") or "").split(",")[-1].strip() or request.headers.get("x-real-ip")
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


_TAGS = {"a", "abbr", "b", "blockquote", "br", "caption", "code", "div", "em", "figcaption", "figure", "h1", "h2",
         "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "ol", "p", "pre", "small", "span", "strong", "sub", "sup",
         "table", "tbody", "td", "tfoot", "th", "thead", "tr", "u", "ul"}
_ATTRS = {"*": {"class", "title"}, "a": {"href", "target"}, "img": {"src", "alt", "width", "height"},
          "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}}


def clean_html(html: str) -> str:
    """Produkt- und Seitentexte: nur erlaubte Formatierung; Skripte und alles Unbekannte werden entfernt."""
    return nh3.clean(html, tags=_TAGS, attributes=_ATTRS, url_schemes={"http", "https", "mailto", "tel"}) if html else ""
