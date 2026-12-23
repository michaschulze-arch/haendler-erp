"""Weboberfläche + automatischer Abruf im Hintergrund.

Copyright (C) 2026 – Lizenz: GNU AGPL v3 mit Zusatzbedingungen nach § 7(b),
siehe LICENSE und ZUSATZBEDINGUNGEN.md.
"""
import hashlib
import io
import json
from decimal import Decimal
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import re
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from .config import dhl_for_account, load_config
from .db import SessionLocal, init_db
from .connectors import CAPABILITY_LABELS, CONNECTORS, get_connector
from .models import (ActivityLog, StockMovement, Company, Invoice, Listing, Order, ShopPage, OrderItem, Product, PurchaseOrder, Supplier,
                     SyncState, EbayKontoloeschung, PurchaseOrderItem, SalesLine)
from . import content as inhalte
from . import accounting as buchhaltung
from . import anmeldung
from . import zahlungen
from . import lager
from . import mailer, protokoll
from . import warnungen
from .shipping import amazon_versand, retouren
from . import produktdaten
from . import rechte
from . import datenschutz
from . import importer
from . import security as sicher
from . import settings as einst
from . import tracking as sendung
from . import stock_sync as bestand
from . import invoicing as rechnung
from . import purchasing as einkauf
from .shipping import service as versand
from .shipping.dhl import PRODUCTS
from .sync import ensure_companies, sync_all
from urllib.parse import quote

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
cfg = load_config()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
BERLIN = ZoneInfo("Europe/Berlin")


def lokal(dt, fmt="%d.%m.%Y %H:%M"):
    """Datenbank speichert UTC -> Anzeige in deutscher Zeit."""
    if not dt:
        return ""
    return dt.replace(tzinfo=timezone.utc).astimezone(BERLIN).strftime(fmt)


templates.env.filters["lokal"] = lokal
scheduler = BackgroundScheduler(timezone="Europe/Berlin")
sync_lock = threading.Lock()

IMPORT_DIR = versand.DATA_DIR / "import"
STATUS_LABELS = {"neu": "Offen", "label_erstellt": "Label erstellt", "versendet": "Versendet",
                 "storniert": "Storniert", "fba": "Versand durch Amazon", "laden": "Im Laden verkauft",
                 "zahlung_offen": "Zahlung offen", "zurueckgestellt": "Zurückgestellt"}


def run_sync():
    if os.environ.get("ERP_OFFLINE") == "1":
        return ["Offline-Betrieb: kein Abruf"]
    if not sync_lock.acquire(blocking=False):
        return ["Abruf läuft bereits"]
    try:
        msgs = sync_all(cfg)
        msgs += versand.report_pending(cfg)  # offene Trackingnummern melden
        msgs += bestand.run_automatic(cfg, SessionLocal)  # Bestand an Kanäle (nur stock_sync: an)
        laden.check_pending_payments()  # offene Shop-Zahlungen abgleichen
        with SessionLocal() as s:
            warnungen.check(cfg, s, versand.DATA_DIR)
        return msgs
    finally:
        sync_lock.release()


@asynccontextmanager
async def lifespan(app):
    init_db()
    ensure_companies(cfg)
    with SessionLocal() as s:
        protokoll.cleanup(s)
        einst.apply(cfg, s)  # Einstellungen aus der Oberfläche
    scheduler.add_job(run_sync, "interval", minutes=cfg.sync_interval_minutes,
                      id="sync", max_instances=1, coalesce=True)
    def refresh_stats():
        from . import auswertung
        with SessionLocal() as s:
            auswertung.refresh_from_orders(s)
            einkauf.refresh_auto_drafts(s)
            datenschutz.run_automatic(cfg, s)
    scheduler.add_job(refresh_stats, "interval", minutes=60, id="auswertung", max_instances=1, coalesce=True)
    scheduler.start()
    def first_run():
        run_sync()
        laden.seed_demo()
    threading.Thread(target=first_run, daemon=True).start()  # direkt beim Start einmal abrufen
    yield
    scheduler.shutdown()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
from . import shop as laden  # noqa: E402

MEDIA_DIR = versand.DATA_DIR / "media"
sicher.OWN_HOSTS.update(h for sh in cfg.shops if sh.domain for h in (sh.domain, "www." + sh.domain, "erp." + sh.domain))
if cfg.public_url:
    from urllib.parse import urlparse as _up
    sicher.OWN_HOSTS.add(_up(cfg.public_url).netloc)
laden.setup(cfg, templates, MEDIA_DIR, ("https://sockenshoppen.de", "sockenshoppen.de"))  # = ATTRIBUTION_URL/TEXT
app.include_router(laden.router)


@app.middleware("http")
async def shop_domains(request: Request, call_next):
    """Aufrufe über eine Shop-Domain landen im Shop; die Verwaltung ist dort nicht erreichbar."""
    sh = laden.shop_for_host(request.headers.get("host", ""))
    path = request.scope["path"]
    if sh and not path.startswith(("/media/", "/sendung", "/ebay/konto-loeschung")):
        request.scope["path"] = f"/shop/{sh.key}" + (path if path != "" else "/")
        request.scope["shop_host"] = True
    if not sicher.same_origin(request):
        return Response("Anfrage abgelehnt (fremde Herkunft).", status_code=403)
    response = await call_next(request)
    p = request.scope["path"]
    user = getattr(request.state, "user", "")
    if user and request.method == "POST":  # jede Änderung eines angemeldeten Benutzers festhalten
        with SessionLocal() as s:
            protokoll.add(s, user, protokoll.label(p), p, sicher.client_ip(request), response.status_code < 400)
    sicher.security_headers(response, admin=not (p.startswith(("/shop/", "/sendung", "/media/")) or request.scope.get("shop_host")))
    return response


from . import ebay_loeschung  # noqa: E402
app.include_router(ebay_loeschung.router)


@app.get("/media/{hash}/{seoname}")
def media_named(hash: str, seoname: str):
    """Bild mit sprechendem Dateinamen (für Google-Bildersuche), z. B. /media/<hash>/anzugsocken-schwarz.jpg."""
    ext = seoname.rsplit(".", 1)[-1].lower() if "." in seoname else ""
    return media(f"{hash}.{ext}")


@app.get("/media/{name}")
def media(name: str):
    if not re.fullmatch(r"[0-9a-f]{24}\.(jpg|jpeg|png|webp|gif)", name):
        raise HTTPException(404)
    path = MEDIA_DIR / name
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})


def _pw_hash(pw: str, salt: bytes) -> str:
    return hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1).hex()


def _user_ok(name: str, pw: str) -> str | None:
    """Prüft weitere Benutzer (Einstellungen → Benutzer). Gibt die Rolle zurück."""
    with SessionLocal() as s:
        users = einst.get(cfg, s, "benutzer") or {}
    u = users.get(name)
    if u and secrets.compare_digest(_pw_hash(pw, bytes.fromhex(u["salt"])), u["hash"]):
        return u.get("role", "lager")
    return None


def _account(name: str) -> tuple[str, str, list] | None:
    """Rolle, Rechte und Passwort-Stempel eines Benutzers. Ändert sich das Passwort, verfallen alte Sitzungen."""
    if name == cfg.web_user:
        return "admin", hashlib.sha256(f"{cfg.secret}:{cfg.web_password}".encode()).hexdigest()[:16], []
    with SessionLocal() as s:
        u = (einst.get(cfg, s, "benutzer") or {}).get(name)
    return (u.get("role", "lager"), u["hash"][:16], u.get("rights", rechte.LAGER)) if u else None


def auth(request: Request):
    data = anmeldung.unsign(cfg, "sitzung", request.cookies.get(anmeldung.COOKIE), anmeldung.SESSION_AGE)
    acc = _account(data["u"]) if data else None
    if acc and cfg.two_factor:
        with SessionLocal() as s:
            if anmeldung.state(cfg, s, data["u"]).get("sid") != data.get("sid"):
                acc = None  # zweiter Faktor zurückgesetzt
    if not acc or acc[1] != data.get("p"):
        if request.method == "GET":
            raise HTTPException(303, headers={"Location": "/login"})
        raise HTTPException(401, "Bitte neu anmelden.")
    role = acc[0]
    request.state.user, request.state.role = data["u"], role
    protokoll.seen(data["u"], sicher.client_ip(request))
    request.state.rights = acc[2]
    if not rechte.allowed(role, acc[2], request.method, request.url.path):
        raise HTTPException(403, "Kein Zugriff – für diesen Bereich fehlt die Berechtigung.")


# ---------------- Anmeldung ----------------

def _set_cookie(request: Request, resp, name: str, value: str, max_age: int):
    https = cfg.public_url.startswith("https") or request.headers.get("x-forwarded-proto") == "https"
    resp.set_cookie(name, value, max_age=max_age, httponly=True, samesite="lax", secure=https)


def _login_page(request: Request, step: str, status: int = 200, **ctx):
    resp = templates.TemplateResponse(request, "login.html", {"step": step, "app_name": cfg.app_name, **ctx},
                                      status_code=status)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _start_session(request: Request, resp, user: str):
    data = {"u": user, "p": _account(user)[1]}
    with SessionLocal() as s:
        protokoll.add(s, user, "Angemeldet", "/login", sicher.client_ip(request))
    protokoll.seen(user, sicher.client_ip(request))
    if cfg.two_factor:
        with SessionLocal() as s:
            data["sid"] = anmeldung.state(cfg, s, user).get("sid")
    _set_cookie(request, resp, anmeldung.COOKIE, anmeldung.sign(cfg, "sitzung", data), anmeldung.SESSION_AGE)
    resp.delete_cookie(anmeldung.PENDING)
    return resp


def _blocked(*keys: str) -> bool:
    return any([sicher.login_blocked(k) for k in keys])


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return _login_page(request, "password")


@app.post("/login")
def login(request: Request, user: str = Form(""), password: str = Form("")):
    ip = sicher.client_ip(request)
    if _blocked(ip):
        return _login_page(request, "password", 429, error="Zu viele Fehlversuche – bitte 15 Minuten warten.")
    admin = secrets.compare_digest(user.encode(), cfg.web_user.encode()) \
        and secrets.compare_digest(password.encode(), cfg.web_password.encode())
    if not admin and (user == cfg.web_user or not _user_ok(user, password)):
        sicher.login_failed(ip)
        with SessionLocal() as s:
            protokoll.add(s, user or "?", "Anmeldung: falsches Passwort", "/login", ip, False)
        return _login_page(request, "password", 401, error="Benutzer oder Passwort falsch.")
    if not cfg.two_factor:
        return _start_session(request, RedirectResponse("/", 303), user)
    with SessionLocal() as s:
        data = anmeldung.state(cfg, s, user)
    pending = {"u": user}
    if not data.get("secret"):
        pending["new"] = secret = anmeldung.new_secret()
        resp = _login_page(request, "setup", secret=secret, qr=anmeldung.qr_svg(secret, user, cfg.app_name))
    else:
        resp = _login_page(request, "code")
    _set_cookie(request, resp, anmeldung.PENDING, anmeldung.sign(cfg, "schritt2", pending), anmeldung.PENDING_AGE)
    return resp


@app.post("/login/code")
def login_code(request: Request, code: str = Form("")):
    pending = anmeldung.unsign(cfg, "schritt2", request.cookies.get(anmeldung.PENDING), anmeldung.PENDING_AGE)
    if not pending:
        return RedirectResponse("/login", 303)
    user, ip = pending["u"], sicher.client_ip(request)
    if _blocked(ip, f"code:{user}"):
        return _login_page(request, "password", 429, error="Zu viele Fehlversuche – bitte 15 Minuten warten.")
    with SessionLocal() as s:
        data = anmeldung.state(cfg, s, user)
        if not data.get("secret") and pending.get("new"):  # Ersteinrichtung
            step = anmeldung.match_step(pending["new"], code.strip().replace(" ", ""))
            if step:
                plain, hashed = anmeldung.recovery_codes()
                anmeldung.save(cfg, s, user, {"secret": pending["new"], "last_step": step, "recovery": hashed,
                                              "sid": secrets.token_hex(8)})
                return _start_session(request, _login_page(request, "recovery", codes=plain), user)
            ok, retry = False, {"step": "setup", "secret": pending["new"],
                                "qr": anmeldung.qr_svg(pending["new"], user, cfg.app_name)}
        else:
            ok, retry = anmeldung.verify(cfg, s, user, code), {"step": "code"}
    if not ok:
        sicher.login_failed(ip)
        sicher.login_failed(f"code:{user}")
        with SessionLocal() as s:
            protokoll.add(s, user, "Anmeldung: falscher Code", "/login/code", ip, False)
        return _login_page(request, status=401, error="Der Code stimmt nicht.", **retry)
    sicher.login_ok(ip)
    sicher.login_ok(f"code:{user}")
    return _start_session(request, RedirectResponse("/", 303), user)


@app.post("/logout", dependencies=[Depends(auth)])
def logout(request: Request):
    if cfg.two_factor:  # neue Sitzungsnummer -> meldet diesen Benutzer überall ab
        with SessionLocal() as s:
            data = anmeldung.state(cfg, s, request.state.user)
            anmeldung.save(cfg, s, request.state.user, {**data, "sid": secrets.token_hex(8)})
    protokoll.ONLINE.pop(request.state.user, None)
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(anmeldung.COOKIE)
    return resp


def nav_counts() -> dict:
    with SessionLocal() as s:
        return {
            "open": s.scalar(select(func.count()).where(Order.status == "neu")) or 0,
            "low": sum(len(g["lines"]) for g in einkauf.suggestions(s)),
            "drafts": s.scalar(select(func.count()).select_from(PurchaseOrder)
                               .where(PurchaseOrder.status == "entwurf")) or 0,
            "sync_errors": s.scalar(select(func.count()).select_from(SyncState)
                                    .where(SyncState.last_error.is_not(None))) or 0,
        }


# Pflichthinweis nach § 7(b) AGPL – siehe ZUSATZBEDINGUNGEN.md. Darf nicht entfernt werden.
ATTRIBUTION_URL = "https://sockenshoppen.de"
ATTRIBUTION_TEXT = "sockenshoppen.de"


def render(request, name, **ctx):
    ctx["nav"] = nav_counts()
    ctx["role"] = getattr(request.state, "role", "admin")
    ctx["user"] = getattr(request.state, "user", "")
    rights = getattr(request.state, "rights", [])
    ctx["can"] = lambda area: ctx["role"] == "admin" or area in rights
    ctx["app_name"] = cfg.app_name
    ctx["attribution_url"], ctx["attribution_text"] = ATTRIBUTION_URL, ATTRIBUTION_TEXT
    ctx["status_labels"] = STATUS_LABELS
    ctx["po_labels"] = einkauf.PO_LABELS
    return templates.TemplateResponse(request, name, ctx)


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
def dashboard(request: Request):
    today = datetime.now(BERLIN).replace(hour=0, minute=0, second=0, microsecond=0)
    today_utc = today.astimezone(timezone.utc).replace(tzinfo=None)
    with SessionLocal() as s:
        stats = {
            "open": s.scalar(select(func.count()).where(Order.status == "neu")) or 0,
            "labels": s.scalar(select(func.count()).where(Order.status == "label_erstellt")) or 0,
            "shipped_today": s.scalar(select(func.count()).where(Order.shipped_at >= today_utc)) or 0,
            "errors": s.scalar(select(func.count()).where(Order.status.in_(["neu", "label_erstellt"]),
                                                          Order.last_error.is_not(None))) or 0,
            "prime": s.scalar(select(func.count()).where(Order.status == "neu", Order.is_prime.is_(True))) or 0,
        }
        by_account = s.execute(select(Order.account_key, func.count()).where(Order.status == "neu")
                               .group_by(Order.account_key)).all()
        oldest = s.scalar(select(func.min(Order.order_date)).where(Order.status == "neu"))
        sync_errors = s.scalars(select(SyncState).where(SyncState.last_error.is_not(None))).all()
        po_ready = s.scalar(select(func.count()).where(PurchaseOrder.status == "entwurf", PurchaseOrder.auto.is_(True)))
    names = {a.key: a for a in cfg.accounts}
    return render(request, "start.html", po_ready=po_ready, stats=stats, oldest=oldest, sync_errors=sync_errors,
                  by_account=sorted(by_account, key=lambda r: -r[1]), names=names,
                  company_names={c.key: c.name for c in cfg.companies})


@app.get("/bestellungen", response_class=HTMLResponse, dependencies=[Depends(auth)])
def orders(request: Request, company: str = "", channel: str = "", status: str = "neu",
           q: str = "", page: int = 1, konto: str = "", merkmal: str = "", msg: str = ""):
    per_page = 100
    with SessionLocal() as s:
        stmt = select(Order).options(selectinload(Order.items), selectinload(Order.company))
        if company:
            stmt = stmt.join(Company).where(Company.key == company)
        if channel:
            stmt = stmt.where(Order.channel == channel)
        if status == "fehler":
            stmt = stmt.where(Order.status.in_(["neu", "label_erstellt"]), Order.last_error.is_not(None))
        elif status:
            stmt = stmt.where(Order.status == status)
        if konto:
            stmt = stmt.where(Order.account_key == konto)
        if merkmal:
            stmt = stmt.where(Order.tags.ilike(f"%{merkmal}%"))
        if q:
            like = f"%{q}%"
            stmt = stmt.where(Order.external_id.ilike(like) | Order.ship_name.ilike(like)
                              | Order.buyer_name.ilike(like))
        total = s.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = s.scalars(stmt.order_by(Order.order_date.desc())
                         .offset((page - 1) * per_page).limit(per_page)).all()
        counts = dict(s.execute(select(Order.status, func.count()).group_by(Order.status)).all())
        counts["fehler"] = s.scalar(select(func.count()).where(
            Order.status.in_(["neu", "label_erstellt"]), Order.last_error.is_not(None))) or 0
        companies = s.scalars(select(Company).order_by(Company.name)).all()
        all_tags = sorted({t.strip() for (tg,) in s.execute(select(Order.tags).where(Order.tags != "",
                           Order.status.in_(["neu", "zurueckgestellt", "label_erstellt"]))).all() for t in tg.split(",") if t.strip()})
    from .kundenmail import DEFAULTS as MAILS
    channels = sorted({a.channel for a in cfg.accounts} | {"shop"})
    return render(request, "orders.html", orders=rows, total=total, page=page, per_page=per_page,
                  counts=counts, companies=companies, channels=channels, all_tags=all_tags, msg=msg,
                  mails={k: v[0] for k, v in MAILS.items()},
                  f={"company": company, "channel": channel, "status": status, "q": q, "konto": konto, "merkmal": merkmal})


@app.get("/bestellung/{order_id}", response_class=HTMLResponse, dependencies=[Depends(auth)])
def order_detail(request: Request, order_id: int):
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                     .where(Order.id == order_id))
        if not o:
            raise HTTPException(404)
    account = next((a for a in cfg.accounts if a.key == o.account_key), None)
    company_key = account.company if account else None
    dhl_accounts = [d for d in cfg.dhl_accounts if d.company == company_key] or cfg.dhl_accounts
    default_dhl = dhl_for_account(cfg, o.account_key)
    weight = product = None
    if default_dhl:
        with SessionLocal() as s:
            o2 = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == order_id))
            weight = versand.order_weight(s, o2, default_dhl)
        product = default_dhl.product_domestic if o.ship_country == "DE" else default_dhl.product_international
    from . import kundenmail
    from .models import Return
    with SessionLocal() as s:
        invoices = s.scalars(select(Invoice).where(Invoice.order_id == order_id)
                             .order_by(Invoice.id)).all()
        mail_log = kundenmail.log_for(s, order_id)
        returns = s.scalars(select(Return).where(Return.order_id == order_id)).all()
    if o.dhl_account:  # Vorgabe aus einer Automatik-Regel
        default_dhl = next((d for d in cfg.dhl_accounts if d.key == o.dhl_account), default_dhl)
    product = o.dhl_product or product
    return render(request, "order.html", one_click=cfg.invoice_on_label and bool(account and account.invoices), o=o, account=account, dhl_accounts=dhl_accounts,
                  default_dhl=default_dhl, weight=weight, product=product, products=PRODUCTS,
                  invoices=invoices, mail_log=mail_log, returns=returns, msg=request.query_params.get("msg", ""),
                  mails={k: v[0] for k, v in kundenmail.DEFAULTS.items()},
                  public_link=(f"{cfg.public_url}/sendung/{sendung.token(cfg.secret, o.id)}" if cfg.public_url else
                               f"/sendung/{sendung.token(cfg.secret, o.id)}"))


@app.post("/bestellung/{order_id}/status", dependencies=[Depends(auth)])
def set_status(order_id: int, status: str = Form(...)):
    if status not in STATUS_LABELS:
        raise HTTPException(400)
    with SessionLocal() as s:
        o = s.get(Order, order_id)
        if status in lager.GONE:
            lager.set_order_booked(s, o, True, "Status von Hand")
        else:
            lager.set_order_booked(s, o, False, "Status von Hand")
        o.status = status
        s.commit()
    return RedirectResponse(f"/bestellung/{order_id}", 303)


@app.post("/bestellung/{order_id}/amazon-versand", response_class=HTMLResponse, dependencies=[Depends(auth)])
def amazon_offers(request: Request, order_id: int, weight_g: int = Form(...), length: float = Form(...),
                  width: float = Form(...), height: float = Form(...), phone: str = Form("")):
    package = {"weight_g": weight_g, "length": length, "width": width, "height": height, "phone": phone.strip()}
    try:
        offers = amazon_versand.offers(cfg, order_id, **package)
    except Exception as e:
        return _back(f"/bestellung/{order_id}", e)
    return render(request, "amazon_versand.html", order_id=order_id, offers=offers, package=package)


@app.post("/bestellung/{order_id}/amazon-label", dependencies=[Depends(auth)])
def amazon_buy(order_id: int, service_id: str = Form(...), offer_id: str = Form(""), weight_g: int = Form(...),
               length: float = Form(...), width: float = Form(...), height: float = Form(...), phone: str = Form("")):
    try:
        amazon_versand.buy(cfg, order_id, service_id, offer_id, weight_g, length, width, height, phone)
    except Exception as e:
        return _back(f"/bestellung/{order_id}", e)
    return RedirectResponse(f"/bestellung/{order_id}", 303)


@app.post("/bestellung/{order_id}/retourenlabel", dependencies=[Depends(auth)])
def return_label(order_id: int, aktion: str = Form("erstellen")):
    from .models import MailLog
    try:
        path = retouren.create_return_label(cfg, order_id)
        msg = "Retourenlabel erstellt"
        if aktion == "mail":
            with SessionLocal() as s:
                o = s.scalar(select(Order).options(selectinload(Order.company)).where(Order.id == order_id))
                subject = f"Ihr Rücksendeetikett zur Bestellung {o.external_id}"
                mailer.send(cfg, o.company.key, o.buyer_email, subject,
                            f"Guten Tag {o.ship_name},\n\nim Anhang finden Sie das Rücksendeetikett. Bitte drucken Sie es aus "
                            f"und kleben Sie es auf das Paket.\n\nFreundliche Grüße\n{o.company.name}",
                            attachments=[("Ruecksendeetikett.pdf", path.read_bytes(), "application/pdf")])
                s.add(MailLog(order_id=o.id, template="retourenlabel", to=o.buyer_email, subject=subject))
                s.commit()
            msg = "Retourenlabel per E-Mail gesendet"
    except Exception as e:
        return _back(f"/bestellung/{order_id}", e)
    return RedirectResponse(f"/bestellung/{order_id}?msg=" + quote(msg), 303)


@app.get("/bestellung/{order_id}/retourenlabel.pdf", dependencies=[Depends(auth)])
def return_label_pdf(order_id: int):
    with SessionLocal() as s:
        o = s.get(Order, order_id)
        info = (o.raw or {}).get("retoure") if o else None
    if not info or not Path(info["datei"]).exists():
        raise HTTPException(404)
    return FileResponse(info["datei"], media_type="application/pdf")


@app.post("/bestellung/{order_id}/label", dependencies=[Depends(auth)])
def label_single(order_id: int, dhl_key: str = Form(""), product: str = Form(""),
                 weight_g: int = Form(0)):
    try:
        versand.create_label(cfg, order_id, dhl_key or None, product or None, weight_g or None)
    except Exception:
        pass  # Fehler steht an der Bestellung
    return RedirectResponse(f"/bestellung/{order_id}", 303)


@app.post("/bestellung/{order_id}/storno", dependencies=[Depends(auth)])
def label_cancel(order_id: int):
    try:
        versand.cancel_label(cfg, order_id)
    except Exception as e:
        with SessionLocal() as s:
            s.get(Order, order_id).last_error = f"Storno: {e}"[:2000]
            s.commit()
    return RedirectResponse(f"/bestellung/{order_id}", 303)


@app.get("/bestellung/{order_id}/lieferschein.pdf", dependencies=[Depends(auth)])
def delivery_note_pdf(order_id: int):
    from . import packliste
    with SessionLocal() as s:
        pdf = packliste.delivery_notes(cfg, s, [order_id]).get(order_id)
    if not pdf:
        raise HTTPException(404)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="lieferschein-{order_id}.pdf"'})


@app.get("/bestellung/{order_id}/label.pdf", dependencies=[Depends(auth)])
def label_pdf(order_id: int):
    with SessionLocal() as s:
        o = s.get(Order, order_id)
    if not o or not o.label_path or not Path(o.label_path).exists():
        raise HTTPException(404)
    return FileResponse(o.label_path, media_type="application/pdf")


@app.post("/labels", dependencies=[Depends(auth)])
def labels_batch(order_ids: list[int] = Form(default=[])):
    pdf, errors = versand.create_labels_batch(cfg, order_ids)
    url = "/druck?anzahl=" + str(len(order_ids) - len(errors))
    if pdf:
        url += "&datei=" + quote(pdf.name)
    return RedirectResponse(url, 303)


@app.post("/stapel", dependencies=[Depends(auth)])
async def batch_action(request: Request):
    """Stapelverarbeitung wie in Billbee: markierte Bestellungen auf einmal bearbeiten."""
    from . import kundenmail, packliste
    f = await request.form()
    ids = [int(x) for x in f.getlist("order_ids") if str(x).isdigit()]
    action, value = (f.get("aktion") or f.get("aktion2") or ""), (f.get("wert") or "").strip()
    back = request.headers.get("referer", "/bestellungen")
    if not ids:
        return RedirectResponse(back, 303)
    msgs = []
    if action in ("versand", "lieferscheine"):
        # Wie Billbee-Stapeldruck: je Bestellung Rechnung (oder Lieferschein, wo keine Rechnung erstellt wird, z. B. OTTO)
        # und direkt dahinter das DHL-Label – vorne die Pickliste
        from pypdf import PdfReader, PdfWriter
        errors, n_labels = [], 0
        if action == "versand":
            for oid in ids:
                try:
                    versand.create_label(cfg, oid)
                    n_labels += 1
                except Exception as e:  # noqa: BLE001
                    errors.append(str(e))
        w = PdfWriter()
        with SessionLocal() as s:
            w.append(io.BytesIO(packliste.build(s, ids, with_slips=False)))
            notes = packliste.delivery_notes(cfg, s, ids)
            orders = s.scalars(select(Order).where(Order.id.in_(ids)).order_by(Order.order_date)).all()
            for o in orders:
                acc = next((a for a in cfg.accounts if a.key == o.account_key), None)
                if action == "versand" and acc and acc.invoices and not o.invoice_id and o.status != "storniert":
                    try:
                        inv = rechnung.create_invoice(cfg, s, o.id)
                        _auto_deliver(s, inv.id)
                    except Exception as e:  # noqa: BLE001
                        errors.append(str(e))
                    s.refresh(o)
                doc = None
                if action == "versand" and o.invoice_id:
                    inv = s.get(Invoice, o.invoice_id)
                    if inv and inv.pdf_path and Path(inv.pdf_path).exists():
                        doc = Path(inv.pdf_path).read_bytes()
                w.append(io.BytesIO(doc or notes[o.id]))
                if action == "versand" and o.label_path and Path(o.label_path).exists():
                    w.append(o.label_path)
        versand.BATCH_DIR.mkdir(parents=True, exist_ok=True)
        out = versand.BATCH_DIR / f"versand-{datetime.now():%Y%m%d-%H%M%S-%f}.pdf"
        with open(out, "wb") as fh:
            w.write(fh)
        url = f"/druck?anzahl={n_labels}&datei=" + quote(out.name)
        if errors:
            url += "&msg=" + quote(" | ".join(errors)[:1200])
        return RedirectResponse(url, 303)
    if action in ("labels_pack", "pack"):
        parts, errors, n = [], [], 0
        with SessionLocal() as s:
            pick = packliste.build(s, ids)
        versand.BATCH_DIR.mkdir(parents=True, exist_ok=True)
        pick_path = versand.BATCH_DIR / f"packliste-{datetime.now():%Y%m%d-%H%M%S-%f}.pdf"
        pick_path.write_bytes(pick)
        parts.append(pick_path)
        if action == "labels_pack":
            label_pdf, errors = versand.create_labels_batch(cfg, ids)
            n = len(ids) - len(errors)
            if label_pdf:
                parts.append(label_pdf)
        out = versand.merge_pdfs(parts, "druck")
        return RedirectResponse(f"/druck?anzahl={n}&datei=" + quote(out.name), 303)
    with SessionLocal() as s:
        orders = s.scalars(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                           .where(Order.id.in_(ids))).all()
        for o in orders:
            if action == "merkmal" and value:
                tags = [t.strip() for t in (o.tags or "").split(",") if t.strip()]
                if value not in tags:
                    o.tags = ", ".join(tags + [value])[:300]
            elif action == "merkmal_weg" and value:
                o.tags = ", ".join(t.strip() for t in (o.tags or "").split(",") if t.strip() and t.strip() != value)
            elif action == "zurueckstellen" and o.status == "neu":
                o.status = "zurueckgestellt"
            elif action == "freigeben" and o.status == "zurueckgestellt":
                o.status = "neu"
            elif action == "regeln" and o.status == "neu":
                from .rules import apply_rules
                apply_rules(s, o, o.company.key)
        s.commit()
        if action.startswith("mail:"):
            for o in orders:
                msgs.append(kundenmail.send(cfg, s, o, action[5:]))
    msg = {"merkmal": f"Merkmal „{value}“ gesetzt", "merkmal_weg": f"Merkmal „{value}“ entfernt",
           "zurueckstellen": "Zurückgestellt", "freigeben": "Freigegeben", "regeln": "Regeln angewendet"}.get(action, "")
    msg = msg or " | ".join(m for m in msgs if m)[:1500] or "Erledigt"
    sep = "&" if "?" in back else "?"
    return RedirectResponse(f"{back.split('&msg=')[0]}{sep}msg=" + quote(msg), 303)


@app.get("/packen", response_class=HTMLResponse, dependencies=[Depends(auth)])
def packing(request: Request, code: str = "", msg: str = ""):
    """Packstation: Lieferschein/Packzettel oder DHL-Label scannen, Artikel abhaken, „Fertig gepackt“."""
    o, hint = None, ""
    code = code.strip()
    with SessionLocal() as s:
        if code:
            o = s.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                         .where((Order.external_id == code) | (Order.tracking_number == code)
                                | (Order.tracking_number == code[-20:]) | (Order.invoice_number == code))
                         .order_by(Order.id.desc()))
            if not o:
                hint = f"Keine Bestellung zu „{code}“ gefunden."
        todo = s.scalars(select(Order).where(Order.status == "label_erstellt", Order.packed_at.is_(None))
                         .order_by(Order.label_created_at)).all()
        prods = {}
        if o:
            skus = [i.sku for i in o.items if i.sku]
            prods = {p.sku: p for p in s.scalars(select(Product).where(Product.company_id == o.company_id,
                                                                        Product.sku.in_(skus)))}
    return render(request, "packen.html", o=o, code=code, hint=hint, msg=msg, todo=todo, prods=prods)


@app.post("/packen/{order_id}/fertig", dependencies=[Depends(auth)])
def packing_done(request: Request, order_id: int):
    with SessionLocal() as s:
        o = s.get(Order, order_id)
        o.packed_at = datetime.utcnow()
        o.packed_by = getattr(request.state, "user", "") or ""
        s.commit()
        ext = o.external_id
    return RedirectResponse("/packen?msg=" + quote(f"{ext} gepackt ✓"), 303)


@app.get("/regeln", response_class=HTMLResponse, dependencies=[Depends(auth)])
def rules_page(request: Request, edit: int = 0, msg: str = ""):
    from . import rules as R
    from .kundenmail import DEFAULTS as MAILS
    from .models import Rule
    from .shipping.dhl import PRODUCTS as DHLP
    with SessionLocal() as s:
        rows = s.scalars(select(Rule).order_by(Rule.position, Rule.id)).all()
        cur = s.get(Rule, edit) if edit else None
    return render(request, "regeln.html", rules=rows, cur=cur, msg=msg, fields=R.FIELDS, ops=R.OPS, actions=R.ACTIONS,
                  statuses=R.STATUSES, dhl_accounts=cfg.dhl_accounts, dhl_products=DHLP, companies=cfg.companies,
                  mails={k: v[0] for k, v in MAILS.items()})


@app.post("/regeln/speichern", dependencies=[Depends(auth)])
async def rules_save(request: Request):
    from .models import Rule
    f = await request.form()
    conds = [{"field": fl, "op": op, "value": (v or "").strip()[:300]}
             for fl, op, v in zip(f.getlist("c_field"), f.getlist("c_op"), f.getlist("c_value")) if fl]
    acts = [{"action": ac, "value": (v or "").strip()[:300]}
            for ac, v in zip(f.getlist("a_action"), f.getlist("a_value")) if ac]
    with SessionLocal() as s:
        r = s.get(Rule, int(f.get("id") or 0)) or Rule()
        r.name = (f.get("name") or "Neue Regel").strip()[:200]
        r.company_key = f.get("company_key", "")
        r.active, r.stop, r.match_all = f.get("active") == "ja", f.get("stop") == "ja", f.get("match_all") != "nein"
        try:
            r.position = int(f.get("position") or 100)
        except ValueError:
            r.position = 100
        r.conditions, r.actions = conds, acts
        s.add(r)
        s.commit()
    return RedirectResponse("/regeln?msg=" + quote("Regel gespeichert"), 303)


@app.post("/regeln/{rule_id}/loeschen", dependencies=[Depends(auth)])
def rules_delete(rule_id: int):
    from .models import Rule
    with SessionLocal() as s:
        r = s.get(Rule, rule_id)
        if r:
            s.delete(r)
            s.commit()
    return RedirectResponse("/regeln?msg=" + quote("Regel gelöscht"), 303)


@app.post("/regeln/anwenden", dependencies=[Depends(auth)])
def rules_apply_open():
    from .rules import apply_rules
    with SessionLocal() as s:
        orders = s.scalars(select(Order).options(selectinload(Order.items), selectinload(Order.company))
                           .where(Order.status == "neu")).all()
        for o in orders:
            apply_rules(s, o, o.company.key)
        s.commit()
    return RedirectResponse("/regeln?msg=" + quote(f"Regeln auf {len(orders)} offene Bestellungen angewendet"), 303)


RETURN_REASONS = ["Passt nicht (Größe)", "Gefällt nicht", "Falscher Artikel geliefert", "Beschädigt / Mangel",
                  "Zu spät geliefert", "Doppelt bestellt", "Ohne Angabe"]
RETURN_LABELS = {"angemeldet": "Angemeldet", "eingegangen": "Eingegangen", "erstattet": "Erstattet", "abgelehnt": "Abgelehnt"}


@app.get("/retouren", response_class=HTMLResponse, dependencies=[Depends(auth)])
def returns_page(request: Request, status: str = "", msg: str = ""):
    from .models import Return
    with SessionLocal() as s:
        stmt = select(Return).options(selectinload(Return.order)).order_by(Return.created_at.desc())
        if status:
            stmt = stmt.where(Return.status == status)
        rows = s.scalars(stmt.limit(300)).all()
        counts = dict(s.execute(select(Return.status, func.count()).group_by(Return.status)).all())
    return render(request, "retouren.html", returns=rows, status=status, counts=counts, labels=RETURN_LABELS, msg=msg)


@app.get("/retoure/neu", response_class=HTMLResponse, dependencies=[Depends(auth)])
def return_new(request: Request, order_id: int):
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.company)).where(Order.id == order_id))
        if not o:
            raise HTTPException(404)
    return render(request, "retoure.html", r=None, o=o, reasons=RETURN_REASONS, labels=RETURN_LABELS)


@app.post("/retoure/anlegen", dependencies=[Depends(auth)])
async def return_create(request: Request):
    from .models import Return
    f = await request.form()
    oid = int(f.get("order_id") or 0)
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.items)).where(Order.id == oid))
        if not o:
            raise HTTPException(404)
        items = []
        for it in o.items:
            try:
                q = max(0, min(int(f.get(f"qty_{it.id}") or 0), int(it.quantity)))
            except ValueError:
                q = 0
            if q:
                items.append({"sku": it.sku, "title": it.title[:200], "qty": q, "restock": f.get(f"restock_{it.id}") == "ja",
                              "unit": str(it.unit_price)})
        if not items:
            return RedirectResponse(f"/retoure/neu?order_id={oid}", 303)
        r = Return(order_id=oid, reason=(f.get("reason") or "")[:200], note=(f.get("note") or "")[:2000], items=items,
                   refund_amount=sum(Decimal(i["unit"]) * i["qty"] for i in items))
        s.add(r)
        s.commit()
        rid = r.id
    return RedirectResponse(f"/retoure/{rid}", 303)


@app.get("/retoure/{rid}", response_class=HTMLResponse, dependencies=[Depends(auth)])
def return_detail(request: Request, rid: int, msg: str = ""):
    from .models import Invoice, Return
    with SessionLocal() as s:
        r = s.get(Return, rid)
        if not r:
            raise HTTPException(404)
        o = s.scalar(select(Order).options(selectinload(Order.items), selectinload(Order.company)).where(Order.id == r.order_id))
        corr = s.get(Invoice, r.correction_invoice_id) if r.correction_invoice_id else None
    return render(request, "retoure.html", r=r, o=o, reasons=RETURN_REASONS, labels=RETURN_LABELS, msg=msg, corr=corr)


@app.post("/retoure/{rid}/eingang", dependencies=[Depends(auth)])
def return_received(rid: int):
    """Ware ist da: Status setzen, ausgewählte Artikel wieder ins Lager, Mail an den Kunden (falls Vorlage automatisch)."""
    from . import kundenmail
    from .models import Return
    with SessionLocal() as s:
        r = s.get(Return, rid)
        o = s.scalar(select(Order).options(selectinload(Order.company)).where(Order.id == r.order_id))
        if r.status == "angemeldet":
            r.status = "eingegangen"
            if not r.restocked:
                for it in r.items:
                    if it.get("restock") and it.get("sku"):
                        p = s.scalar(select(Product).where(Product.company_id == o.company_id, Product.sku == it["sku"]))
                        if p:
                            lager.book(s, p, int(it["qty"]), "Retoure", o.external_id)
                r.restocked = True
            s.commit()
            m = kundenmail.send(cfg, s, o, "retoure_eingang", only_auto=True)
        else:
            m = "Bereits gebucht"
    return RedirectResponse(f"/retoure/{rid}?msg=" + quote("Eingang gebucht. " + (m or "")), 303)


@app.post("/retoure/{rid}/erstatten", dependencies=[Depends(auth)])
async def return_refund(request: Request, rid: int):
    """Erstattung festhalten, Gutschrift (Rechnungskorrektur nur für die Retoure-Artikel) und Kunden-Mail."""
    from . import kundenmail
    from .models import Return
    f = await request.form()
    with SessionLocal() as s:
        r = s.get(Return, rid)
        o = s.scalar(select(Order).options(selectinload(Order.company)).where(Order.id == r.order_id))
        try:
            amount = Decimal((f.get("amount") or str(r.refund_amount)).replace(",", "."))
        except Exception:  # noqa: BLE001
            amount = Decimal(str(r.refund_amount))
        r.refund_amount, r.status = amount, "erstattet"
        msgs = []
        if f.get("gutschrift") == "ja" and o.invoice_id and not r.correction_invoice_id:
            try:
                corr = rechnung.create_correction(cfg, s, o.invoice_id, {i["sku"]: i["qty"] for i in r.items if i.get("sku")},
                                                  shipping=f.get("versand") == "ja")
                r.correction_invoice_id = corr.id
                msgs.append(f"Gutschrift {corr.number} erstellt")
            except Exception as e:  # noqa: BLE001
                msgs.append(f"Gutschrift nicht erstellt: {e}")
        s.commit()
        betrag = f"{amount:.2f} €".replace(".", ",")
        msgs.append(kundenmail.send(cfg, s, o, "erstattung", {"betrag": betrag}, only_auto=True) or "")
    note = "Bitte die Erstattung beim Marktplatz bzw. Zahlungsanbieter auslösen – das ERP zahlt kein Geld aus."
    return RedirectResponse(f"/retoure/{rid}?msg=" + quote(" · ".join(m for m in msgs if m) + " " + note), 303)


@app.post("/retoure/{rid}/ablehnen", dependencies=[Depends(auth)])
def return_reject(rid: int):
    from .models import Return
    with SessionLocal() as s:
        r = s.get(Return, rid)
        r.status = "abgelehnt"
        s.commit()
    return RedirectResponse(f"/retoure/{rid}", 303)


@app.get("/druck", response_class=HTMLResponse, dependencies=[Depends(auth)])
def print_page(request: Request, datei: str = "", anzahl: int = 0, msg: str = ""):
    with SessionLocal() as s:
        failed = s.scalars(select(Order).where(Order.status == "neu", Order.last_error.is_not(None))
                           .order_by(Order.order_date)).all()
    return render(request, "druck.html", datei=datei, anzahl=anzahl, failed=failed, msg=msg)


@app.get("/druck/{name}", dependencies=[Depends(auth)])
def print_file(name: str):
    path = (versand.BATCH_DIR / name).resolve()
    if path.parent != versand.BATCH_DIR.resolve() or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf")


@app.post("/versandmeldung", dependencies=[Depends(auth)])
def report_now():
    msgs = versand.report_pending(cfg) or ["Nichts zu melden"]
    return RedirectResponse("/abruf?msg=" + quote(" | ".join(msgs)[:1500]), 303)


@app.get("/lager", response_class=HTMLResponse, dependencies=[Depends(auth)])
def stock(request: Request, company: str = "", only_low: bool = False, group: str = "",
          q: str = "", supplier: str = ""):
    with SessionLocal() as s:
        reserved_q = (select(OrderItem.sku, Order.company_id, func.sum(OrderItem.quantity))
                      .join(Order).where(Order.status.in_(lager.RESERVED))
                      .group_by(OrderItem.sku, Order.company_id))
        reserved = {(sku, cid): int(n) for sku, cid, n in s.execute(reserved_q).all()}
        stmt = select(Product).options(selectinload(Product.supplier)).join(Company)
        if company:
            stmt = stmt.where(Company.key == company)
        if group:
            stmt = stmt.where(Product.group == group)
        if supplier:
            stmt = stmt.where(Product.supplier_id == int(supplier))
        if q:
            like = f"%{q}%"
            stmt = stmt.where(Product.sku.ilike(like) | Product.name.ilike(like) | Product.ean.ilike(like))
        products = s.scalars(stmt.order_by(Product.sku)).all()
        groups = [g for g in s.scalars(select(Product.group).distinct().order_by(Product.group)).all() if g]
        companies = {c.id: c for c in s.scalars(select(Company)).all()}
        suppliers = s.scalars(select(Supplier).order_by(Supplier.name)).all()
    rows = []
    for p in products:
        r = reserved.get((p.sku, p.company_id), 0)
        avail = p.stock - r
        low = p.min_stock > 0 and avail <= p.min_stock
        if only_low and not low:
            continue
        rows.append({"p": p, "reserved": r, "available": avail, "low": low,
                     "company": companies[p.company_id]})
    return render(request, "stock.html", rows=rows, companies=list(companies.values()),
                  suppliers=suppliers, groups=groups,
                  ohne_pflicht=sum(1 for r in rows if produktdaten.missing(r["p"])),
                  f={"company": company, "only_low": only_low, "group": group, "q": q,
                     "supplier": supplier})


@app.get("/lager/artikel/{product_id}", response_class=HTMLResponse, dependencies=[Depends(auth)])
def product_edit(request: Request, product_id: int, ok: str = ""):
    with SessionLocal() as s:
        p = s.scalar(select(Product).options(selectinload(Product.supplier)).where(Product.id == product_id))
        if not p:
            raise HTTPException(404)
        company = s.get(Company, p.company_id)
        suppliers = s.scalars(select(Supplier).order_by(Supplier.name)).all()
        listings = inhalte.listings_for_product(s, p)
    names = {a.key: a.name for a in cfg.accounts}
    master = {**inhalte.EMPTY, **(p.content or {})}
    return render(request, "artikel.html", p=p, company=company, suppliers=suppliers, ok=ok,
                  listings=listings, names=names, master=master, pflichtfelder=produktdaten.FIELDS)


@app.post("/lager/artikel/{product_id}", dependencies=[Depends(auth)])
async def product_save(request: Request, product_id: int):
    f = await request.form()
    with SessionLocal() as s:
        p = s.get(Product, product_id)
        for field in ("name", "ean", "brand", "group", "supplier_sku"):
            setattr(p, field, (f.get(field) or "").strip())
        lager.set_stock(s, p, int(f.get("stock") or 0), "Korrektur von Hand")
        for field in ("min_stock", "reorder_qty", "weight_g"):
            setattr(p, field, int(f.get(field) or 0))
        p.purchase_price = float((f.get("purchase_price") or "0").replace(",", "."))
        p.supplier_id = int(f["supplier_id"]) if f.get("supplier_id") else None
        p.sync_stock = f.get("sync_stock") == "ja"
        p.shop_visible = f.get("shop_visible") == "ja"
        p.price = float((f.get("price") or "0").replace(",", "."))
        p.parent_sku = (f.get("parent_sku") or "").strip()
        p.variant_label = (f.get("variant_label") or "").strip()
        p.slug = laden.slugify(f.get("slug") or "") if f.get("slug") else ""
        s.commit()
    return RedirectResponse(f"/lager/artikel/{product_id}?ok=Gespeichert", 303)


def _movements(s, sku: str, limit: int | None):
    stmt = select(StockMovement, Company.name).join(Company, Company.id == StockMovement.company_id)
    if sku:
        stmt = stmt.where(StockMovement.sku == sku.strip())
    return s.execute(stmt.order_by(StockMovement.id.desc()).limit(limit)).all()


@app.get("/lager/inventur", response_class=HTMLResponse, dependencies=[Depends(auth)])
def inventory_page(request: Request, company: str = "", msg: str = ""):
    with SessionLocal() as s:
        companies = s.scalars(select(Company).order_by(Company.name)).all()
        c = next((x for x in companies if x.key == company), companies[0] if companies else None)
        rows = lager.open_counts(s, c.id) if c else []
    return render(request, "inventur.html", companies=companies, c=c, rows=rows, msg=msg)


@app.post("/lager/inventur", dependencies=[Depends(auth)])
def inventory_scan(company: str = Form(...), code: str = Form(""), menge: int = Form(1), gesamt: str = Form("")):
    with SessionLocal() as s:
        c = s.scalar(select(Company).where(Company.key == company))
        p = lager.count(s, c.id, code, min(menge, 100000), gesamt == "ja") if c else None
        s.commit()
        msg = f"{p.sku}: erfasst" if p else f"„{code[:40]}“ nicht eindeutig gefunden (SKU oder EAN prüfen)"
    return RedirectResponse(f"/lager/inventur?company={quote(company)}&msg=" + quote(msg), 303)


@app.post("/lager/inventur/abschluss", dependencies=[Depends(auth)])
def inventory_finish(company: str = Form(...), aktion: str = Form(...)):
    with SessionLocal() as s:
        c = s.scalar(select(Company).where(Company.key == company))
        if aktion == "buchen":
            msg = f"{lager.finish_count(s, c.id, datetime.utcnow().strftime('%d.%m.%Y'))} Differenz(en) gebucht"
        else:
            for row, _ in lager.open_counts(s, c.id):
                s.delete(row)
            msg = "Zählung verworfen, Bestand unverändert"
        s.commit()
    return RedirectResponse(f"/lager/inventur?company={quote(company)}&msg=" + quote(msg), 303)


@app.get("/lager/journal", response_class=HTMLResponse, dependencies=[Depends(auth)])
def stock_journal(request: Request, sku: str = ""):
    with SessionLocal() as s:
        rows = _movements(s, sku, 500)
        products = s.scalars(select(Product).where(Product.stock > 0)).all()
    value = sum(p.stock * float(p.purchase_price or 0) for p in products)
    missing = sum(1 for p in products if not p.purchase_price)
    return render(request, "lagerjournal.html", rows=rows, sku=sku, value=value, missing=missing)


@app.get("/lager/journal.csv", dependencies=[Depends(auth)])
def stock_journal_csv(sku: str = ""):
    import csv
    import io

    def safe(v: str) -> str:  # Excel soll Texte nie als Formel ausführen
        return "'" + v if v[:1] in ("=", "+", "-", "@") else v

    with SessionLocal() as s:
        rows = _movements(s, sku, None)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Zeit (UTC)", "Firma", "SKU", "Vorgang", "Beleg", "Menge", "Bestand danach"])
    for m, company in rows:
        w.writerow([m.created_at.strftime("%d.%m.%Y %H:%M"), safe(company), safe(m.sku), m.reason, safe(m.ref),
                    m.qty, m.stock_after])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="lagerjournal.csv"'})


@app.post("/lager/artikel/{product_id}/pflichtangaben", dependencies=[Depends(auth)])
async def compliance_save(request: Request, product_id: int):
    form = await request.form()
    with SessionLocal() as s:
        p = s.get(Product, product_id)
        if not p:
            raise HTTPException(404)
        n = produktdaten.save(s, p, form, form.get("marke") == "ja")
    return RedirectResponse(f"/lager/artikel/{product_id}?ok=" + quote(f"Pflichtangaben für {n} Artikel gespeichert"), 303)


@app.get("/lager/pflichtangaben.csv", dependencies=[Depends(auth)])
def compliance_csv():
    with SessionLocal() as s:
        products = s.scalars(select(Product).order_by(Product.sku)).all()
    return Response(produktdaten.as_csv(products), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="pflichtangaben.csv"'})


@app.get("/lieferanten", response_class=HTMLResponse, dependencies=[Depends(auth)])
def suppliers_page(request: Request):
    with SessionLocal() as s:
        sups = s.scalars(select(Supplier).order_by(Supplier.name)).all()
        counts = dict(s.execute(select(Product.supplier_id, func.count())
                                .group_by(Product.supplier_id)).all())
    return render(request, "lieferanten.html", suppliers=sups, counts=counts)


@app.post("/lieferanten", dependencies=[Depends(auth)])
def add_supplier(name: str = Form(...), email: str = Form(""), lead_time_days: int = Form(30),
                 contact: str = Form(""), supplier_id: str = Form(""), note: str = Form("")):
    with SessionLocal() as s:
        sup = s.get(Supplier, int(supplier_id)) if supplier_id else Supplier()
        sup.name, sup.email, sup.lead_time_days = name.strip(), email.strip(), lead_time_days
        sup.contact, sup.note = contact.strip(), note
        s.add(sup)
        s.commit()
    return RedirectResponse("/lieferanten", 303)


@app.get("/lager/import", response_class=HTMLResponse, dependencies=[Depends(auth)])
def import_form(request: Request, fehler: str = "", ok: str = ""):
    with SessionLocal() as s:
        companies = s.scalars(select(Company).order_by(Company.name)).all()
    return render(request, "import.html", companies=companies, fehler=fehler, ok=ok, step="upload",
                  labels=importer.LABELS)


@app.post("/lager/import", response_class=HTMLResponse, dependencies=[Depends(auth)])
async def import_upload(request: Request):
    """Schritt 1: Datei hochladen und Vorschau zeigen. Es wird noch nichts gespeichert."""
    form = await request.form()
    upload = form.get("datei")
    company_id = int(form.get("company_id"))
    raw = await upload.read() if upload else b""
    header, rows = importer.parse(importer.decode(raw))
    mapping = importer.detect(header)
    if "sku" not in mapping:
        return _back("/lager/import", Exception("Keine SKU-/Artikelnummer-Spalte erkannt. Gefundene Spalten: "
                                                + ", ".join(header[:30])))
    token = secrets.token_hex(8)
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    (IMPORT_DIR / f"{token}.csv").write_bytes(raw)
    recs = importer.records(header, rows, mapping)
    with SessionLocal() as s:
        stats = importer.preview(s, company_id, recs)
        company = s.get(Company, company_id)
    unused = [h for i, h in enumerate(header) if i not in mapping.values()]
    return render(request, "import.html", step="preview", token=token, company=company,
                  mapping={k: header[v] for k, v in mapping.items()}, labels=importer.LABELS,
                  sample=recs[:10], stats=stats, unused=unused, fehler="", ok="")


@app.post("/lager/import/{token}", dependencies=[Depends(auth)])
def import_apply(token: str, company_id: int = Form(...), overwrite_stock: str = Form("")):
    """Schritt 2: nach Bestätigung wirklich übernehmen."""
    if not re.fullmatch(r"[0-9a-f]{16}", token):
        raise HTTPException(400)
    path = IMPORT_DIR / f"{token}.csv"
    if not path.exists():
        return _back("/lager/import", Exception("Importdatei abgelaufen, bitte erneut hochladen"))
    header, rows = importer.parse(importer.decode(path.read_bytes()))
    recs = importer.records(header, rows, importer.detect(header))
    with SessionLocal() as s:
        res = importer.apply(s, company_id, recs, overwrite_stock == "ja")
    path.unlink()
    return _back("/lager/import?ok=" + quote(f"{res['created']} Artikel angelegt, {res['updated']} aktualisiert"))


@app.get("/abruf", response_class=HTMLResponse, dependencies=[Depends(auth)])
def sync_status(request: Request, msg: str = ""):
    with SessionLocal() as s:
        states = {st.account_key: st for st in s.scalars(select(SyncState)).all()}
    caps = {a.key: CONNECTORS[a.channel].capabilities() for a in cfg.accounts if a.channel in CONNECTORS}
    return render(request, "sync.html", accounts=cfg.accounts, states=states, msg=msg,
                  interval=cfg.sync_interval_minutes, caps=caps, cap_labels=CAPABILITY_LABELS)


@app.post("/abruf", dependencies=[Depends(auth)])
def sync_now():
    msgs = run_sync()
    return RedirectResponse("/abruf?msg=" + quote(" | ".join(msgs)[:1500]), 303)


# ---------------- Einkauf (Stufe 3) ----------------
# Es wird nie automatisch bestellt: Versand nur über die Bestätigungsseite.

def _back(url: str, err: Exception | None = None):
    if err:
        url += ("&" if "?" in url else "?") + "fehler=" + quote(str(err)[:500])
    return RedirectResponse(url, 303)


@app.get("/einkauf", response_class=HTMLResponse, dependencies=[Depends(auth)])
def purchasing(request: Request, fehler: str = ""):
    with SessionLocal() as s:
        groups = einkauf.suggestions(s)
        pos = s.scalars(select(PurchaseOrder).options(
            selectinload(PurchaseOrder.items), selectinload(PurchaseOrder.supplier),
            selectinload(PurchaseOrder.company)).order_by(PurchaseOrder.created_at.desc()).limit(100)).all()
        companies = s.scalars(select(Company).order_by(Company.name)).all()
        suppliers = s.scalars(select(Supplier).order_by(Supplier.name)).all()
    return render(request, "einkauf.html", groups=groups, pos=pos, companies=companies,
                  suppliers=suppliers, fehler=fehler)


@app.post("/einkauf/vorbereiten", dependencies=[Depends(auth)])
def po_prepare():
    from . import auswertung
    with SessionLocal() as s:
        auswertung.refresh_from_orders(s)
        einkauf.refresh_auto_drafts(s)
    return RedirectResponse("/einkauf", 303)


@app.post("/einkauf/entwurf", dependencies=[Depends(auth)])
def po_draft(company_id: int = Form(...), supplier_id: int = Form(...), leer: str = Form("")):
    with SessionLocal() as s:
        try:
            po = einkauf.create_empty_draft(s, company_id, supplier_id) if leer \
                else einkauf.create_draft(s, company_id, supplier_id)
        except einkauf.PurchaseError as e:
            return _back("/einkauf", e)
    return _back(f"/einkauf/{po.id}")


@app.get("/einkauf/{po_id}", response_class=HTMLResponse, dependencies=[Depends(auth)])
def po_detail(request: Request, po_id: int, fehler: str = "", ok: str = ""):
    with SessionLocal() as s:
        try:
            po = einkauf.load(s, po_id)
        except einkauf.PurchaseError:
            raise HTTPException(404)
    return render(request, "einkauf_detail.html", po=po, fehler=fehler, ok=ok)


@app.post("/einkauf/{po_id}/speichern", dependencies=[Depends(auth)])
async def po_save(request: Request, po_id: int):
    form = await request.form()
    qty = {int(k[4:]): int(v or 0) for k, v in form.items() if k.startswith("qty_")}
    with SessionLocal() as s:
        try:
            einkauf.update_draft(s, po_id, qty, form.get("note", ""), form.get("add_sku", ""),
                                 int(form.get("add_qty") or 0))
        except (einkauf.PurchaseError, ValueError) as e:
            return _back(f"/einkauf/{po_id}", e)
    return _back(f"/einkauf/{po_id}?ok=Gespeichert")


@app.exception_handler(einkauf.PurchaseError)
def purchase_error(request: Request, e: einkauf.PurchaseError):
    return Response(str(e), status_code=404, media_type="text/plain; charset=utf-8")


@app.get("/einkauf/{po_id}/pdf", dependencies=[Depends(auth)])
def po_pdf(po_id: int):
    with SessionLocal() as s:
        po = einkauf.load(s, po_id)
        cc = next((c for c in cfg.companies if c.key == po.company.key), None)
        pdf = einkauf.render_pdf(po, cc)
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{po.number}.pdf"'})


@app.get("/einkauf/{po_id}/senden", response_class=HTMLResponse, dependencies=[Depends(auth)])
def po_confirm(request: Request, po_id: int, fehler: str = ""):
    with SessionLocal() as s:
        po = einkauf.load(s, po_id)
    if po.status != "entwurf":
        return _back(f"/einkauf/{po_id}")
    cc = next((c for c in cfg.companies if c.key == po.company.key), None)
    return render(request, "einkauf_senden.html", po=po, fehler=fehler,
                  smtp_ok=bool(cc and cc.smtp.get("host")), bcc=cc.email if cc else "")


@app.post("/einkauf/{po_id}/senden", dependencies=[Depends(auth)])
def po_send(po_id: int, bestaetigt: str = Form("")):
    with SessionLocal() as s:
        try:
            to = einkauf.send(cfg, s, po_id, confirmed=(bestaetigt == "ja"))
        except Exception as e:
            return _back(f"/einkauf/{po_id}/senden", e)
    return _back(f"/einkauf/{po_id}?ok=" + quote(f"Bestellung an {to} gesendet"))


@app.post("/einkauf/{po_id}/wareneingang", dependencies=[Depends(auth)])
async def po_receive(request: Request, po_id: int):
    form = await request.form()
    rec = {int(k[4:]): int(v or 0) for k, v in form.items() if k.startswith("rec_")}
    with SessionLocal() as s:
        try:
            einkauf.receive(s, po_id, rec)
        except (einkauf.PurchaseError, ValueError) as e:
            return _back(f"/einkauf/{po_id}", e)
    return _back(f"/einkauf/{po_id}?ok=Wareneingang+gebucht")


@app.post("/einkauf/{po_id}/storno", dependencies=[Depends(auth)])
def po_cancel(po_id: int):
    with SessionLocal() as s:
        try:
            einkauf.cancel(s, po_id)
        except einkauf.PurchaseError as e:
            return _back(f"/einkauf/{po_id}", e)
    return _back(f"/einkauf/{po_id}?ok=Storniert")


# ---------------- Rechnungen (Stufe 4) ----------------

@app.post("/bestellung/{order_id}/rechnung", dependencies=[Depends(auth)])
def invoice_create(order_id: int):
    with SessionLocal() as s:
        try:
            inv = rechnung.create_invoice(cfg, s, order_id)
            _auto_deliver(s, inv.id)
        except Exception as e:
            with SessionLocal() as s2:
                s2.get(Order, order_id).last_error = f"Rechnung: {e}"[:2000]
                s2.commit()
    return RedirectResponse(f"/bestellung/{order_id}", 303)


def _auto_deliver(s, invoice_id: int):
    if cfg.invoice_auto_deliver:
        try:
            rechnung.deliver(cfg, s, invoice_id)
        except Exception:
            pass  # Fehler steht an der Rechnung


@app.post("/rechnungen/erstellen", dependencies=[Depends(auth)])
def invoices_batch(order_ids: list[int] = Form(default=[])):
    ok, errors = 0, []
    for oid in order_ids:
        with SessionLocal() as s:
            try:
                inv = rechnung.create_invoice(cfg, s, oid)
                _auto_deliver(s, inv.id)
                ok += 1
            except Exception as e:
                errors.append(str(e))
    msg = f"{ok} Rechnung(en) erstellt" + (". Nicht erstellt: " + " | ".join(errors) if errors else "")
    return RedirectResponse("/rechnungen?msg=" + quote(msg[:1500]), 303)


@app.get("/rechnungen", response_class=HTMLResponse, dependencies=[Depends(auth)])
def invoices_page(request: Request, company: str = "", q: str = "", monat: str = "", msg: str = ""):
    with SessionLocal() as s:
        stmt = select(Invoice).options(selectinload(Invoice.company)).join(Company)
        if company:
            stmt = stmt.where(Company.key == company)
        if q:
            stmt = stmt.where(Invoice.number.ilike(f"%{q}%"))
        if monat:
            y, m_ = map(int, monat.split("-"))
            start = datetime(y, m_, 1)
            end = datetime(y + (m_ == 12), m_ % 12 + 1, 1)
            stmt = stmt.where(Invoice.invoice_date >= start, Invoice.invoice_date < end)
        invoices = s.scalars(stmt.order_by(Invoice.id.desc()).limit(300)).all()
        orders = {o.id: o for o in s.scalars(select(Order).where(
            Order.id.in_([i.order_id for i in invoices if i.order_id]))).all()}
        companies = s.scalars(select(Company).order_by(Company.name)).all()
        corrected = set(s.scalars(select(Invoice.corrects_id).where(Invoice.corrects_id.is_not(None))).all())
    return render(request, "rechnungen.html", invoices=invoices, orders=orders, companies=companies,
                  corrected=corrected, msg=msg, f={"company": company, "q": q, "monat": monat})


@app.get("/rechnung/{invoice_id}.pdf", dependencies=[Depends(auth)])
def invoice_pdf(invoice_id: int):
    with SessionLocal() as s:
        inv = s.get(Invoice, invoice_id)
    if not inv or not Path(inv.pdf_path).exists():
        raise HTTPException(404)
    return FileResponse(inv.pdf_path, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{inv.number}.pdf"'})


@app.post("/rechnung/{invoice_id}/korrektur", dependencies=[Depends(auth)])
def invoice_correct(invoice_id: int, bestaetigt: str = Form("")):
    if bestaetigt != "ja":
        return RedirectResponse("/rechnungen?msg=" + quote("Korrektur nicht bestätigt"), 303)
    with SessionLocal() as s:
        try:
            corr = rechnung.create_correction(cfg, s, invoice_id)
            msg = f"Rechnungskorrektur {corr.number} erstellt"
        except Exception as e:
            msg = f"Fehler: {e}"
    return RedirectResponse("/rechnungen?msg=" + quote(msg), 303)


@app.post("/rechnung/{invoice_id}/zustellen", dependencies=[Depends(auth)])
def invoice_deliver(invoice_id: int):
    with SessionLocal() as s:
        try:
            msg = rechnung.deliver(cfg, s, invoice_id)
        except Exception as e:
            msg = f"Fehler: {e}"
        number = s.get(Invoice, invoice_id).number
    return RedirectResponse("/rechnungen?msg=" + quote(f"{number}: {msg}"), 303)


# ---------------- Inhalte / Angebote ----------------
# Änderungen werden nur als Entwurf gespeichert und erst nach Bestätigung übertragen.

def _content_from_form(form) -> dict:
    bullets = [form.get(f"bullet_{i}", "").strip() for i in range(1, 11)]
    images = []
    for i in range(0, 30):
        url = (form.get(f"img_url_{i}") or "").strip()
        if url:
            images.append({"url": url, "alt": (form.get(f"img_alt_{i}") or "").strip(),
                           "id": form.get(f"img_id_{i}") or ""})
    c = {"title": (form.get("title") or "").strip(), "bullets": [b for b in bullets if b],
         "description": (form.get("description") or "").strip(),
         "keywords": (form.get("keywords") or "").strip(), "images": images}
    for f in ("seo_title", "seo_description"):
        if f in form:
            c[f] = form.get(f, "").strip()
    return c


@app.get("/inhalte", response_class=HTMLResponse, dependencies=[Depends(auth)])
def listings_page(request: Request, konto: str = "", q: str = "", entwuerfe: bool = False, msg: str = ""):
    with SessionLocal() as s:
        stmt = select(Listing)
        if konto:
            stmt = stmt.where(Listing.account_key == konto)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(Listing.sku.ilike(like) | Listing.asin.ilike(like) | Listing.external_id.ilike(like))
        rows = s.scalars(stmt.order_by(Listing.account_key, Listing.sku).limit(1000)).all()
    if entwuerfe:
        rows = [r for r in rows if r.draft]
    readable = [a for a in cfg.accounts if "listings_read" in CONNECTORS[a.channel].capabilities()]
    names = {a.key: a.name for a in cfg.accounts}
    return render(request, "inhalte.html", rows=rows, readable=readable, names=names, msg=msg,
                  f={"konto": konto, "q": q, "entwuerfe": entwuerfe})


@app.post("/inhalte/abrufen", dependencies=[Depends(auth)])
def listings_pull(konto: str = Form(...)):
    with SessionLocal() as s:
        try:
            msg = inhalte.pull(cfg, s, konto)
        except Exception as e:
            msg = f"Fehler: {e}"
    return RedirectResponse("/inhalte?konto=" + quote(konto) + "&msg=" + quote(msg[:800]), 303)


@app.get("/inhalte/{listing_id}", response_class=HTMLResponse, dependencies=[Depends(auth)])
def listing_edit(request: Request, listing_id: int, msg: str = ""):
    with SessionLocal() as s:
        row = s.get(Listing, listing_id)
        if not row:
            raise HTTPException(404)
        products = s.scalars(select(Product).where(Product.company_id == row.company_id,
                                                   Product.sku.in_(row.skus or [row.sku]))).all()
    cls = CONNECTORS.get(row.channel)
    acc = next((a for a in cfg.accounts if a.key == row.account_key), None)
    work = {**inhalte.EMPTY, **(row.draft or row.live or {})}
    hints = inhalte.check(cfg, row, work) if row.draft else []
    return render(request, "inhalt.html", row=row, work=work, fields=cls.content_fields if cls else set(),
                  image_alt=cls.image_alt if cls else False, limits=cls.limits if cls else {},
                  can_write="listings_write" in (cls.capabilities() if cls else []),
                  account=acc, products=products, hints=hints, msg=msg,
                  hints_blocking=any(not h.startswith("Hinweis") for h in hints))


@app.post("/inhalte/{listing_id}/entwurf", dependencies=[Depends(auth)])
async def listing_save(request: Request, listing_id: int):
    form = await request.form()
    with SessionLocal() as s:
        inhalte.save_draft(s, listing_id, _content_from_form(form))
    return RedirectResponse(f"/inhalte/{listing_id}?msg=" + quote("Entwurf gespeichert – noch nicht übertragen"), 303)


@app.post("/inhalte/{listing_id}/pruefen", dependencies=[Depends(auth)])
def listing_validate(listing_id: int):
    with SessionLocal() as s:
        try:
            res = inhalte.validate(cfg, s, listing_id)
            msg = "Prüfung: " + (" | ".join(res) if res else "keine Beanstandung")
        except Exception as e:
            msg = f"Fehler: {e}"
    return RedirectResponse(f"/inhalte/{listing_id}?msg=" + quote(msg[:1500]), 303)


@app.post("/inhalte/{listing_id}/uebertragen", dependencies=[Depends(auth)])
def listing_push(listing_id: int, bestaetigt: str = Form("")):
    with SessionLocal() as s:
        try:
            msg = "Übertragen: " + " | ".join(inhalte.push(cfg, s, listing_id, bestaetigt == "ja"))
        except Exception as e:
            msg = f"Fehler: {e}"
    return RedirectResponse(f"/inhalte/{listing_id}?msg=" + quote(msg[:1500]), 303)


@app.post("/inhalte/{listing_id}/verwerfen", dependencies=[Depends(auth)])
def listing_discard(listing_id: int):
    with SessionLocal() as s:
        inhalte.discard_draft(s, listing_id)
    return RedirectResponse(f"/inhalte/{listing_id}?msg=" + quote("Entwurf verworfen"), 303)


@app.post("/lager/artikel/{product_id}/inhalt", dependencies=[Depends(auth)])
async def product_content_save(request: Request, product_id: int):
    form = await request.form()
    c = _content_from_form(form)
    c["seo_title"], c["seo_description"] = form.get("seo_title", ""), form.get("seo_description", "")
    with SessionLocal() as s:
        p = s.get(Product, product_id)
        p.content = c
        s.commit()
        n = inhalte.apply_master(s, product_id) if form.get("uebernehmen") else 0
    msg = "Stamm-Inhalt gespeichert" + (f" und als Entwurf in {n} Angebot(e) übernommen – bitte dort prüfen und übertragen" if form.get("uebernehmen") else "")
    return RedirectResponse(f"/lager/artikel/{product_id}?ok=" + quote(msg), 303)


# ---------------- Bestandsabgleich ----------------

@app.get("/bestand", response_class=HTMLResponse, dependencies=[Depends(auth)])
def stock_sync_page(request: Request, konto: str = "", msg: str = ""):
    accounts = [a for a in cfg.accounts if a.channel in CONNECTORS
                and "stock" in CONNECTORS[a.channel].capabilities()]
    acc = next((a for a in accounts if a.key == konto), accounts[0] if accounts else None)
    rows = []
    if acc:
        with SessionLocal() as s:
            rows = bestand.plan(cfg, s, acc.key)
            managed = s.scalar(select(func.count()).select_from(Product).where(Product.sync_stock.is_(True))) or 0
    else:
        managed = 0
    return render(request, "bestand.html", accounts=accounts, acc=acc, rows=rows, msg=msg, managed=managed)


@app.post("/bestand/senden", dependencies=[Depends(auth)])
def stock_sync_send(konto: str = Form(...), bestaetigt: str = Form(""), alle: str = Form("")):
    if bestaetigt != "ja":
        msg = "Fehler: Bitte bestätigen Sie das Senden"
    else:
        with SessionLocal() as s:
            try:
                msg = bestand.push(cfg, s, konto, only_changed=not alle)
            except Exception as e:
                msg = f"Fehler: {e}"
    return RedirectResponse(f"/bestand?konto={quote(konto)}&msg=" + quote(msg), 303)


# ---------------- Buchhaltung ----------------

def _period(zeitraum: str, von: str, bis: str):
    now = datetime.utcnow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if von and bis:
        a, b = datetime.fromisoformat(von), datetime.fromisoformat(bis) + timedelta(days=1)
    elif zeitraum == "monat":
        a, b = today.replace(day=1), today + timedelta(days=1)
    elif zeitraum == "vormonat":
        b = today.replace(day=1)
        a = (b - timedelta(days=1)).replace(day=1)
    elif zeitraum == "jahr":
        a, b = today.replace(month=1, day=1), today + timedelta(days=1)
    elif zeitraum == "vorjahr":
        a, b = today.replace(year=today.year - 1, month=1, day=1), today.replace(month=1, day=1)
    elif zeitraum == "365":
        a, b = today - timedelta(days=365), today + timedelta(days=1)
    else:  # 30 Tage
        a, b = today - timedelta(days=30), today + timedelta(days=1)
    span = b - a
    return a, b, a - span, a  # Zeitraum und Vergleichszeitraum davor


@app.get("/auswertungen", response_class=HTMLResponse, dependencies=[Depends(auth)])
def stats_page(request: Request, zeitraum: str = "30", von: str = "", bis: str = "", kanal: str = "", marke: str = "",
               firma: str = "", msg: str = ""):
    from . import auswertung as A
    a, b, pa, pb = _period(zeitraum, von, bis)
    with SessionLocal() as s:
        comp = s.scalar(select(Company).where(Company.key == firma)) if firma else None
        cid = comp.id if comp else None
        k, k_prev = A.kpis(s, a, b, cid, kanal), A.kpis(s, pa, pb, cid, kanal)
        ly = A.kpis(s, a.replace(year=a.year - 1), b.replace(year=b.year - 1), cid, kanal)
        months = A.monthly(s, 24, cid, kanal)
        plat = A.by_platform(s, a, b, cid)
        top = A.top_articles(s, a, b, cid, kanal, 100, marke)
        kanaele = [p for (p,) in s.execute(select(SalesLine.platform).distinct()).all() if p]
        n_lines = s.scalar(select(func.count()).select_from(SalesLine)) or 0
        companies = s.scalars(select(Company).order_by(Company.name)).all()
    return render(request, "auswertungen.html", k=k, k_prev=k_prev, ly=ly, months=months, plat=plat, top=top,
                  kanaele=sorted(kanaele), n_lines=n_lines, companies=companies, msg=msg,
                  f={"zeitraum": zeitraum, "von": von, "bis": bis, "kanal": kanal, "marke": marke, "firma": firma},
                  von_d=a, bis_d=b - timedelta(days=1))


@app.get("/auswertungen/statistik", response_class=HTMLResponse, dependencies=[Depends(auth)])
def statistics_page(request: Request, ansicht: str = "monat", firma: str = "", kanal: str = "", shop: str = "",
                    q: str = ""):
    from . import auswertung as A
    ansicht = ansicht if ansicht in ("tag", "woche", "monat") else "monat"
    names = {a.key: a.name for a in cfg.accounts}
    with SessionLocal() as s:
        comp = s.scalar(select(Company).where(Company.key == firma)) if firma else None
        raw = [x for (x,) in s.execute(select(SalesLine.shop).distinct()).all() if x]
        # gleich benannte Anbindungen (alt aus Billbee, neu direkt) zählen als ein Shop
        matching = [x for x in raw if names.get(x, x) == shop] if shop else None
        r = A.statistics(s, ansicht, comp.id if comp else None, kanal, matching, search=q[:100])
        merged = {}
        for row in r["shops"]:
            name = names.get(row["name"], row["name"])
            m = merged.setdefault(name, {"name": name, "jetzt": 0.0, "vorjahr": 0.0})
            m["jetzt"] += row["jetzt"]
            m["vorjahr"] += row["vorjahr"]
        r["shops"] = sorted(merged.values(), key=lambda m: -m["jetzt"])
        kanaele = sorted(p for (p,) in s.execute(select(SalesLine.platform).distinct()).all() if p)
        companies = s.scalars(select(Company).order_by(Company.name)).all()
    return render(request, "statistik.html", r=r, companies=companies, kanaele=kanaele,
                  shop_names=sorted({names.get(x, x) for x in raw}),
                  f={"ansicht": ansicht, "firma": firma, "kanal": kanal, "shop": shop, "q": q[:100]})


@app.get("/auswertungen/verpackung", response_class=HTMLResponse, dependencies=[Depends(auth)])
def packaging_page(request: Request, jahr: int = 0):
    jahr = jahr if 2000 < jahr < 2100 else datetime.utcnow().year
    rows = []
    with SessionLocal() as s:
        for c in s.scalars(select(Company).order_by(Company.name)).all():
            cc = next((x for x in cfg.companies if x.key == c.key), None)
            inv = (cc.invoice if cc else {}) or {}
            sent = s.scalar(select(func.count()).select_from(Order).where(
                Order.company_id == c.id, Order.label_created_at >= datetime(jahr, 1, 1),
                Order.label_created_at < datetime(jahr + 1, 1, 1))) or 0
            rows.append({"firma": c.name, "lucid": inv.get("lucid", ""), "system": inv.get("dual_system", ""),
                         "pakete": sent, "papier": sent * int(inv.get("pack_paper") or 0) / 1000,
                         "kunststoff": sent * int(inv.get("pack_plastic") or 0) / 1000})
    return render(request, "verpackung.html", rows=rows, jahr=jahr)


@app.get("/auswertungen/gewinn", response_class=HTMLResponse, dependencies=[Depends(auth)])
def profit_page(request: Request, zeitraum: str = "30", firma: str = "", kanal: str = "", mwst: str = "19",
                gebuehr: str = "0", versand: str = "0", msg: str = ""):
    from . import auswertung as A

    def num(v: str) -> float:
        try:
            return max(float(v.replace(",", ".")), 0)
        except ValueError:
            return 0.0

    a, b, _, _ = _period(zeitraum, "", "")
    with SessionLocal() as s:
        comp = s.scalar(select(Company).where(Company.key == firma)) if firma else None
        r = A.profit(s, a, b, comp.id if comp else None, kanal, num(mwst), num(gebuehr), num(versand))
        kanaele = sorted(p for (p,) in s.execute(select(SalesLine.platform).distinct()).all() if p)
        companies = s.scalars(select(Company).order_by(Company.name)).all()
    return render(request, "gewinn.html", r=r, companies=companies, kanaele=kanaele, msg=msg,
                  f={"zeitraum": zeitraum, "firma": firma, "kanal": kanal, "mwst": mwst, "gebuehr": gebuehr,
                     "versand": versand})


@app.post("/auswertungen/gewinn/ek", dependencies=[Depends(auth)])
async def profit_prices(request: Request):
    form = await request.form()
    saved = 0
    with SessionLocal() as s:
        for key, value in form.items():
            v = str(value).strip().replace("€", "").replace(",", ".")
            if not key.startswith("ek_") or not v:
                continue
            try:
                price, p = float(v), s.get(Product, int(key[3:]))
            except ValueError:
                continue
            if p and 0 < price < 100000:
                p.purchase_price, saved = price, saved + 1
        s.commit()
    return RedirectResponse("/auswertungen/gewinn?msg=" + quote(f"{saved} Einkaufspreise gespeichert"), 303)


@app.get("/auswertungen/artikel.csv", dependencies=[Depends(auth)])
def stats_csv(zeitraum: str = "30", von: str = "", bis: str = "", kanal: str = "", marke: str = ""):
    from . import auswertung as A
    a, b, _, _ = _period(zeitraum, von, bis)
    with SessionLocal() as s:
        top = A.top_articles(s, a, b, None, kanal, 100000, marke)
    lines = ["Artikelnummer;Artikel;Marke;Menge;Umsatz brutto;Anteil %;Bestand"]
    for t in top:
        lines.append(f'{t["sku"]};"{t["titel"].replace(chr(34), "")}";{t["marke"]};{t["menge"]};'
                     f'{t["umsatz"]:.2f}'.replace(".", ",") + f';{t["anteil"]:.1f}'.replace(".", ",") + f';{t["bestand"] if t["bestand"] is not None else ""}')
    return Response("\ufeff" + "\n".join(lines), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="artikel-{a:%Y%m%d}-{b:%Y%m%d}.csv"'})


@app.post("/auswertungen/aufbauen", dependencies=[Depends(auth)])
def stats_rebuild():
    from . import auswertung as A
    with SessionLocal() as s:
        n = 0
        for c in s.scalars(select(Company)).all():
            n += A.rebuild_from_archive(s, c.id, log=lambda m: None)
        n2 = A.refresh_from_orders(s, days=3650)
    return RedirectResponse("/auswertungen?msg=" + quote(f"Neu aufgebaut: {n} Positionen aus Billbee, {n2} aus dem ERP"), 303)


@app.get("/einkaufsplanung", response_class=HTMLResponse, dependencies=[Depends(auth)])
def planning_page(request: Request, lieferant: int = 0, marke: str = "", reichweite: int = 60, lieferzeit: str = "",
                  nur_vorschlag: str = "", msg: str = ""):
    from . import auswertung as A
    from .models import Supplier
    with SessionLocal() as s:
        sup = s.scalars(select(Supplier).order_by(Supplier.name)).all()
        companies = s.scalars(select(Company).order_by(Company.name)).all()
        rows = A.planning(s, None, lieferant or None, marke, int(lieferzeit) if lieferzeit.isdigit() else None, reichweite)
        brands = sorted({b for (b,) in s.execute(select(Product.brand).distinct()).all() if b})
    if nur_vorschlag:
        rows = [r for r in rows if r["vorschlag"]]
    return render(request, "einkaufsplanung.html", companies=companies, rows=rows, suppliers=sup, brands=brands, msg=msg,
                  f={"lieferant": lieferant, "marke": marke, "reichweite": reichweite, "lieferzeit": lieferzeit,
                     "nur_vorschlag": nur_vorschlag},
                  summe=sum(r["vorschlag"] for r in rows))


@app.post("/einkaufsplanung/verkaeufe", dependencies=[Depends(auth)])
async def sales_history_import(company_id: int = Form(...), datei: UploadFile = File(...)):
    from . import verkaufsimport
    raw = await datei.read(30_000_000)
    with SessionLocal() as s:
        try:
            r = verkaufsimport.importieren(s, company_id, importer.decode(raw))
            msg = (f"{r['neu']} Verkaufszeilen übernommen, {r['doppelt']} schon vorhanden, "
                   f"{r['unlesbar']} nicht lesbar.")
        except verkaufsimport.ImportFehler as e:
            msg = f"Fehler: {e}"
    return RedirectResponse("/einkaufsplanung?msg=" + quote(msg), 303)


@app.post("/einkaufsplanung/entwurf", dependencies=[Depends(auth)])
async def planning_draft(request: Request):
    """Vorschlag als Bestell-ENTWURF anlegen. Versendet wird nichts – das bestätigst du im Einkauf selbst."""
    from . import purchasing
    from .models import Supplier
    f = await request.form()
    sid = int(f.get("lieferant") or 0)
    qty = {int(k[2:]): int(v) for k, v in f.items() if k.startswith("q_") and str(v).isdigit() and int(v) > 0}
    if not sid or not qty:
        return RedirectResponse("/einkaufsplanung?msg=" + quote("Bitte Lieferant wählen und Mengen angeben"), 303)
    with SessionLocal() as s:
        prods = s.scalars(select(Product).where(Product.id.in_(qty))).all()
        by_company = defaultdict(dict)
        for p in prods:
            by_company[p.company_id][p.id] = qty[p.id]
        made = []
        for cid, q in by_company.items():
            po = purchasing.create_empty_draft(s, cid, sid)
            for p in [x for x in prods if x.id in q]:
                s.add(PurchaseOrderItem(po_id=po.id, product_id=p.id, sku=p.sku, name=p.name, ean=p.ean or "",
                                        supplier_sku=p.supplier_sku or "", qty_ordered=q[p.id], unit_price=p.purchase_price or 0))
            s.commit()
            made.append(po.number)
        sname = s.get(Supplier, sid).name
    return RedirectResponse("/einkauf?msg=" + quote(f"Entwurf {', '.join(made)} für {sname} angelegt – bitte prüfen und erst dann senden"), 303)


@app.post("/einkaufsplanung/zuordnen", dependencies=[Depends(auth)])
async def planning_assign(request: Request):
    """Alle Artikel einer Marke einem Lieferanten zuordnen (z. B. Max Lindner → Atut)."""
    f = await request.form()
    sid, marke = int(f.get("lieferant") or 0), (f.get("marke") or "").strip()
    if not sid or not marke:
        return RedirectResponse("/einkaufsplanung?msg=" + quote("Lieferant und Marke wählen"), 303)
    with SessionLocal() as s:
        n = 0
        for p in s.scalars(select(Product).where(Product.brand == marke)):
            p.supplier_id = sid
            n += 1
        s.commit()
    return RedirectResponse(f"/einkaufsplanung?lieferant={sid}&msg=" + quote(f"{n} Artikel von {marke} zugeordnet"), 303)


@app.get("/billbee-archiv", response_class=HTMLResponse, dependencies=[Depends(auth)])
def billbee_archive_page(request: Request, q: str = "", jahr: str = "", page: int = 1):
    from .models import BillbeeArchive as BA
    with SessionLocal() as s:
        stmt = select(BA)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(BA.order_number.ilike(like) | BA.invoice_number.ilike(like) | BA.customer.ilike(like))
        if jahr.isdigit():
            stmt = stmt.where(BA.order_date >= datetime(int(jahr), 1, 1), BA.order_date < datetime(int(jahr) + 1, 1, 1))
        total = s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = s.scalars(stmt.order_by(BA.order_date.desc()).offset((page - 1) * 100).limit(100)).all()
        stats = {"alle": s.scalar(select(func.count()).select_from(BA)) or 0,
                 "rechnungen": s.scalar(select(func.count()).select_from(BA).where(BA.invoice_number != "")) or 0,
                 "pdfs": s.scalar(select(func.count()).select_from(BA).where(BA.pdf_path != "")) or 0,
                 "erste": s.scalar(select(func.min(BA.order_date))), "letzte": s.scalar(select(func.max(BA.order_date)))}
    return render(request, "billbee_archiv.html", rows=rows, total=total, q=q, jahr=jahr, page=page, stats=stats)


@app.get("/billbee-archiv/{bid}.pdf", dependencies=[Depends(auth)])
def billbee_archive_pdf(bid: str):
    from .models import BillbeeArchive as BA
    with SessionLocal() as s:
        row = s.get(BA, bid)
    if not row or not row.pdf_path or not Path(row.pdf_path).exists():
        raise HTTPException(404)
    data = Path(row.pdf_path).read_bytes()
    if hashlib.sha256(data).hexdigest() != row.pdf_sha256:
        raise HTTPException(500, "Prüfsumme stimmt nicht – Datei wurde verändert!")
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{row.invoice_number}.pdf"'})


@app.get("/buchhaltung", response_class=HTMLResponse, dependencies=[Depends(auth)])
def accounting_page(request: Request, company: str = "", monat: str = "", msg: str = ""):
    if not monat:
        now = datetime.now(BERLIN)
        y, m_ = (now.year, now.month - 1) if now.month > 1 else (now.year - 1, 12)
        monat = f"{y}-{m_:02d}"  # Standard: Vormonat
    with SessionLocal() as s:
        companies = s.scalars(select(Company).order_by(Company.name)).all()
        comp = next((c for c in companies if c.key == company), companies[0] if companies else None)
        rows = buchhaltung.load_invoices(s, comp, monat) if comp else []
    summary = buchhaltung.oss_summary(rows)
    cc = next((c for c in cfg.companies if comp and c.key == comp.key), None)
    datev_ok = bool(cc and cc.datev.get("berater") and cc.datev.get("mandant"))
    return render(request, "buchhaltung.html", companies=companies, comp=comp, monat=monat, rows=rows,
                  summary=summary, msg=msg, datev_ok=datev_ok)


@app.get("/buchhaltung/paket", dependencies=[Depends(auth)])
def accounting_zip(company: str, monat: str):
    if not re.fullmatch(r"\d{4}-\d{2}", monat):
        raise HTTPException(400)
    with SessionLocal() as s:
        try:
            name, data = buchhaltung.month_package(cfg, s, company, monat)
        except buchhaltung.AccountingError as e:
            return RedirectResponse(f"/buchhaltung?company={quote(company)}&monat={monat}&msg=" + quote(f"Fehler: {e}"), 303)
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------- Öffentliche Sendungsverfolgung (ohne Anmeldung) ----------------

def _public(request, name, **ctx):
    ctx.update(app_name=cfg.app_name, attribution_url=ATTRIBUTION_URL, attribution_text=ATTRIBUTION_TEXT,
               status_labels=STATUS_LABELS)
    return templates.TemplateResponse(request, name, ctx)


def _tracking_view(request, o):
    from .shipping.dhl import tracking_url as dhl_url
    return _public(request, "sendung.html", o=o, steps=sendung.steps(o), noindex=True,
                   dhl_url=dhl_url(o.tracking_number) if o.tracking_number else "")


@app.get("/sendung", response_class=HTMLResponse)
def tracking_form(request: Request):
    return _public(request, "sendung.html", o=None, error="", noindex=False)


@app.post("/sendung", response_class=HTMLResponse)
def tracking_lookup(request: Request, bestellnummer: str = Form(""), plz: str = Form("")):
    if not sendung.allowed(sicher.client_ip(request)):
        return _public(request, "sendung.html", o=None, noindex=True,
                       error="Zu viele Anfragen. Bitte versuchen Sie es in einigen Minuten erneut.")
    with SessionLocal() as s:
        o = sendung.lookup(s, bestellnummer, plz)
    if not o:
        return _public(request, "sendung.html", o=None, noindex=True,
                       error="Keine Bestellung gefunden. Bitte Bestellnummer und Postleitzahl prüfen.")
    return _tracking_view(request, o)


@app.get("/sendung/{tok}", response_class=HTMLResponse)
def tracking_direct(request: Request, tok: str):
    with SessionLocal() as s:
        o = sendung.order_from_token(s, cfg.secret, tok)
    if not o:
        raise HTTPException(404)
    return _tracking_view(request, o)


@app.get("/robots.txt", response_class=Response)
def robots():
    return Response("User-agent: *\nAllow: /sendung$\nDisallow: /\n", media_type="text/plain")


# ---------------- Shop-Verwaltung ----------------

@app.post("/lager/artikel/{product_id}/bild", dependencies=[Depends(auth)])
async def product_image_upload(product_id: int, datei: list[UploadFile] = File(...), alt: str = Form("")):
    added = 0
    with SessionLocal() as s:
        p = s.get(Product, product_id)
        content = dict(p.content or {})
        images = list(content.get("images") or [])
        for f in datei:
            data = await f.read()
            if not data:
                continue
            try:
                url = laden.save_image(data, f.filename or "bild.jpg")
            except ValueError as e:
                return RedirectResponse(f"/lager/artikel/{product_id}?ok=" + quote(f"Fehler: {e}"), 303)
            images.append({"url": url, "alt": alt.strip(), "id": ""})
            added += 1
        content["images"] = images
        p.content = content
        s.commit()
    return RedirectResponse(f"/lager/artikel/{product_id}?ok=" + quote(f"{added} Bild(er) hochgeladen"), 303)


@app.get("/shops", response_class=HTMLResponse, dependencies=[Depends(auth)])
def shops_admin(request: Request, shop: str = "", msg: str = ""):
    sh = next((x for x in cfg.shops if x.key == shop), cfg.shops[0] if cfg.shops else None)
    info = {}
    if sh:
        with SessionLocal() as s:
            pg = laden.pages(s, sh)
            company = s.scalar(select(Company).where(Company.key == sh.company))
            products = s.scalars(select(Product).where(Product.company_id == company.id)
                                 .order_by(Product.parent_sku, Product.sku)).all()
            info = {"pages": pg, "missing": laden.missing_legal(s, sh), "products": products,
                    "checks": laden.readiness(cfg, s, sh),
                    "visible": sum(1 for p in products if p.shop_visible and float(p.price or 0) > 0),
                    "orders": s.scalar(select(func.count()).select_from(Order).where(Order.account_key == sh.key)) or 0}
    from .payments import PROVIDERS as pay
    return render(request, "shops.html", shops=cfg.shops, sh=sh, info=info, msg=msg, legal=laden.LEGAL,
                  providers=pay)


@app.post("/shops/{key}/seite", dependencies=[Depends(auth)])
def shop_page_save(key: str, slug: str = Form(...), title: str = Form(""), body: str = Form("")):
    laden.shop_by_key(key)
    with SessionLocal() as s:
        pg = s.get(ShopPage, (key, slug)) or ShopPage(shop_key=key, slug=slug)
        pg.title, pg.body = title.strip(), body
        s.add(pg)
        s.commit()
    return RedirectResponse(f"/shops?shop={key}&msg=" + quote("Gespeichert"), 303)


@app.post("/shops/{key}/sichtbar", dependencies=[Depends(auth)])
async def shop_visibility(request: Request, key: str):
    """Häkchen und Preise für mehrere Artikel auf einmal speichern."""
    form = await request.form()
    sh = laden.shop_by_key(key)
    with SessionLocal() as s:
        company = s.scalar(select(Company).where(Company.key == sh.company))
        for p in s.scalars(select(Product).where(Product.company_id == company.id)).all():
            if f"price_{p.id}" in form:
                p.shop_visible = form.get(f"vis_{p.id}") == "ja"
                try:
                    p.price = float((form.get(f"price_{p.id}") or "0").replace(",", "."))
                except ValueError:
                    pass
        s.commit()
    return RedirectResponse(f"/shops?shop={key}&msg=" + quote("Artikel gespeichert"), 303)


@app.post("/bestellung/{order_id}/notiz", dependencies=[Depends(auth)])
async def order_note(request: Request, order_id: int):
    f = await request.form()
    with SessionLocal() as s:
        o = s.get(Order, order_id)
        o.tags = ", ".join(t.strip() for t in (f.get("tags") or "").split(",") if t.strip())[:300]
        o.note = (f.get("note") or "")[:5000]
        s.commit()
    return RedirectResponse(f"/bestellung/{order_id}?msg=" + quote("Gespeichert"), 303)


@app.post("/bestellung/{order_id}/mail", dependencies=[Depends(auth)])
async def order_mail(request: Request, order_id: int):
    from . import kundenmail
    f = await request.form()
    with SessionLocal() as s:
        o = s.scalar(select(Order).options(selectinload(Order.company)).where(Order.id == order_id))
        msg = kundenmail.send(cfg, s, o, f.get("vorlage", ""))
    return RedirectResponse(f"/bestellung/{order_id}?msg=" + quote(msg), 303)


@app.post("/bestellung/{order_id}/bezahlt", dependencies=[Depends(auth)])
def order_mark_paid(order_id: int):
    laden.mark_paid(order_id)
    return RedirectResponse(f"/bestellung/{order_id}", 303)


@app.post("/bestellung/{order_id}/erstatten", dependencies=[Depends(auth)])
def order_cancel_refund(request: Request, order_id: int):
    with SessionLocal() as s:
        try:
            msg = zahlungen.cancel_order(cfg, s, order_id)
        except Exception as e:  # noqa: BLE001
            msg = f"Fehler: {e}"
    return RedirectResponse(f"/bestellung/{order_id}?msg=" + quote(msg[:500]), 303)


@app.get("/zahlungen", response_class=HTMLResponse, dependencies=[Depends(auth)])
def payments_page(request: Request):
    return render(request, "zahlungen.html", hits=None, rest=[], error="")


@app.post("/zahlungen", response_class=HTMLResponse, dependencies=[Depends(auth)])
async def payments_import(request: Request, datei: UploadFile = File(...)):
    hits, rest, error = [], [], ""
    try:
        entries = zahlungen.parse_camt(await datei.read(20_000_000))
        with SessionLocal() as s:
            found, rest = zahlungen.match(s, entries)
            for e, oid in found:
                number = s.get(Order, oid).external_id
                if laden.mark_paid(oid):
                    hits.append((e, oid, number))
    except zahlungen.ZahlungError as e:
        error = str(e)
    return render(request, "zahlungen.html", hits=hits, rest=rest, error=error)


@app.post("/inhalte/{listing_id}/in-shop", dependencies=[Depends(auth)])
def listing_to_shop(listing_id: int):
    with SessionLocal() as s:
        try:
            msg = inhalte.import_to_products(s, listing_id, laden.save_image)
        except Exception as e:
            msg = f"Fehler: {e}"
    return RedirectResponse(f"/inhalte/{listing_id}?msg=" + quote(msg), 303)



@app.post("/lager/paket", response_class=HTMLResponse, dependencies=[Depends(auth)])
async def package_upload(request: Request):
    """Produktpaket (JSON, z. B. Shopify-Export) hochladen – Schritt 1: Vorschau."""
    import json as _json
    form = await request.form()
    company_id = int(form.get("company_id"))
    raw = await form["datei"].read()
    try:
        products = _json.loads(raw.decode("utf-8-sig"))
        assert isinstance(products, list)
    except Exception:
        return _back("/lager/import", Exception("Die Datei ist kein gültiges Produktpaket (JSON-Liste)"))
    token = secrets.token_hex(8)
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    (IMPORT_DIR / f"{token}.json").write_bytes(raw)
    with SessionLocal() as s:
        stats = importer.package_preview(s, company_id, products)
        company = s.get(Company, company_id)
    return render(request, "import.html", step="paket", token=token, company=company, stats=stats,
                  labels=importer.LABELS, fehler="", ok="")


@app.post("/lager/paket/{token}", dependencies=[Depends(auth)])
def package_apply(token: str, company_id: int = Form(...), bestand: str = Form("")):
    import json as _json
    if not re.fullmatch(r"[0-9a-f]{16}", token):
        raise HTTPException(400)
    path = IMPORT_DIR / f"{token}.json"
    if not path.exists():
        return _back("/lager/import", Exception("Importdatei abgelaufen, bitte erneut hochladen"))
    products = _json.loads(path.read_bytes().decode("utf-8-sig"))
    with SessionLocal() as s:
        res = importer.package_apply(s, company_id, products, laden.save_image, take_stock=(bestand == "ja"))
    path.unlink()
    return _back("/lager/import?ok=" + quote(f"{res['created']} Artikel angelegt, {res['updated']} aktualisiert, "
                                             f"{res['images']} Bilder auf den Server geladen – jetzt unter „Eigener Shop“ prüfen"))


# ---------------- Einstellungen (Kanäle, DHL, Firmendaten, Zahlungsarten) ----------------
from dataclasses import asdict as _asdict  # noqa: E402

PRODUCT_KEYS = ["V01PAK", "V62KP", "V53WPAK", "V66WPI"]


def _sync_states():
    with SessionLocal() as s:
        return {st.account_key: st for st in s.scalars(select(SyncState)).all()}


@app.get("/einstellungen", response_class=HTMLResponse, dependencies=[Depends(auth)])
def settings_page(request: Request, tab: str = "kanaele", msg: str = ""):
    channels = {k: c for k, c in CONNECTORS.items() if c.fields}
    accounts = [a for a in cfg.accounts if a.channel in channels]
    firma = {c.key: c for c in cfg.companies}
    with SessionLocal() as s:
        ebay_del_count = s.scalar(select(func.count()).select_from(EbayKontoloeschung)) or 0
    ebay_del = {"ready": all(ebay_loeschung.env()), "endpoint": ebay_loeschung.env()[1]}
    users = {}
    if tab == "benutzer":
        with SessionLocal() as s:
            users = {k: {"role": v.get("role"), "rights": v.get("rights", rechte.LAGER)}
                     for k, v in (einst.get(cfg, s, "benutzer") or {}).items()}
    mail_tpls = {}
    if tab == "mails":
        from . import kundenmail
        with SessionLocal() as s:
            for c in cfg.companies:
                mail_tpls[c.key] = [(k, v[0], kundenmail.template(s, c.key, k)) for k, v in kundenmail.DEFAULTS.items()]
    seo_pages = {}
    if tab == "shop":
        from . import shop as laden
        with SessionLocal() as s:
            for sh in cfg.shops:
                company = s.scalar(select(Company).where(Company.key == sh.company))
                if not company:
                    continue
                items = laden.group_products(laden.visible_products(s, sh), {})
                names = [("kategorie", g) for g in sorted({i["group"] for i in items if i["group"]})] + \
                        [("marke", b) for b in sorted({i["brand"] for i in items if i["brand"]})]
                rows = []
                for kind, name in names:
                    slug = f"{kind}-{laden.slugify(name)}"[:100]
                    pg = s.get(ShopPage, (sh.key, slug))
                    rows.append({"kind": kind, "name": name, "slug": slug, "intro": pg.title if pg else "",
                                 "text": pg.body if pg else ""})
                seo_pages[sh.key] = rows
    return render(request, "einstellungen.html", bereiche=rechte.BEREICHE, lager_vorgabe=rechte.LAGER, tab=tab, msg=msg, channels=channels, accounts=accounts,
                  seo_pages=seo_pages, mail_tpls=mail_tpls, users=users, admin_name=cfg.web_user,
                  ebay_del=ebay_del, ebay_del_count=ebay_del_count,
                  states=_sync_states(), companies=cfg.companies, dhl=cfg.dhl_accounts, shops=cfg.shops,
                  firma=firma, clean=einst.clean, products=PRODUCTS, product_keys=PRODUCT_KEYS,
                  clean_lines=lambda lines: "\n".join(str(l) for l in (lines or []) if einst.clean(str(l))))


@app.get("/einstellungen/konto", response_class=HTMLResponse, dependencies=[Depends(auth)])
def account_form(request: Request, key: str = "", channel: str = "", company: str = "", msg: str = ""):
    acc = next((a for a in cfg.accounts if a.key == key), None)
    if acc:
        channel = acc.channel
    if channel not in CONNECTORS or not CONNECTORS[channel].fields:
        raise HTTPException(404)
    return render(request, "einstellungen_konto.html", acc=acc, cls=CONNECTORS[channel], channel=channel,
                  company=acc.company if acc else (company or cfg.companies[0].key), companies=cfg.companies,
                  dhl=cfg.dhl_accounts, msg=msg, clean=einst.clean, state=_sync_states().get(key))


@app.post("/einstellungen/konto", dependencies=[Depends(auth)])
async def account_save(request: Request):
    f = await request.form()
    channel = f["channel"]
    cls = CONNECTORS[channel]
    key = f.get("key") or ""
    old = next((a for a in cfg.accounts if a.key == key), None)
    if not key:
        n = 1
        while any(a.key == f"{f['company']}-{channel}-{n}" for a in cfg.accounts):
            n += 1
        key = f"{f['company']}-{channel}-{n}"
    creds = dict(old.credentials) if old else {}
    for name, _label, kind in cls.fields:
        val = (f.get(f"cred_{name}") or "").strip()
        if val or kind != "secret":  # leeres Passwortfeld = bisherigen Wert behalten
            creds[name] = val
    data = {"key": key, "company": f["company"], "channel": channel, "name": (f.get("name") or "").strip() or f"{cls.title} {key}",
            "active": f.get("active") == "ja", "credentials": creds, "dhl": f.get("dhl") or None,
            "invoices": f.get("invoices") == "ja" and channel != "billbee", "invoice_delivery": f.get("invoice_delivery", "keine"),
            "stock_sync": f.get("stock_sync", "aus"), "stock_buffer": int(f.get("stock_buffer") or 0)}
    with SessionLocal() as s:
        einst.put(cfg, s, f"konto:{key}", data)
        einst.apply(cfg, s)
    msg = "Gespeichert"
    if f.get("testen"):
        msg = _test_account(key)
    return RedirectResponse(f"/einstellungen/konto?key={quote(key)}&msg=" + quote(msg), 303)


def _test_account(key: str) -> str:
    from datetime import timedelta
    acc = next(a for a in cfg.accounts if a.key == key)
    try:
        orders = get_connector(acc.channel, acc.credentials).fetch_orders(datetime.utcnow() - timedelta(days=2))
        return f"Verbindung OK – {len(orders)} Bestellungen der letzten 2 Tage gefunden"
    except Exception as e:
        return f"Fehler: Verbindung fehlgeschlagen – {type(e).__name__}: {str(e)[:300]}"


@app.post("/einstellungen/konto/loeschen", dependencies=[Depends(auth)])
def account_delete(key: str = Form(...)):
    with SessionLocal() as s:
        einst.delete(s, f"konto:{key}")
    cfg.accounts[:] = [a for a in cfg.accounts if a.key != key]
    return RedirectResponse("/einstellungen?msg=" + quote("Kanal entfernt (Bestellungen bleiben erhalten)"), 303)


@app.get("/einstellungen/dhl", response_class=HTMLResponse, dependencies=[Depends(auth)])
def dhl_form(request: Request, key: str = "", company: str = "", msg: str = ""):
    d = next((x for x in cfg.dhl_accounts if x.key == key), None)
    return render(request, "einstellungen_dhl.html", d=d, company=d.company if d else (company or cfg.companies[0].key),
                  companies=cfg.companies, msg=msg, clean=einst.clean, products=PRODUCTS, product_keys=PRODUCT_KEYS)


@app.post("/einstellungen/dhl", dependencies=[Depends(auth)])
async def dhl_save(request: Request):
    f = await request.form()
    key = f.get("key") or ""
    old = next((x for x in cfg.dhl_accounts if x.key == key), None)
    if not key:
        n = 1
        while any(x.key == f"{f['company']}-dhl-{n}" for x in cfg.dhl_accounts):
            n += 1
        key = f"{f['company']}-dhl-{n}"
    base = _asdict(old) if old else {}
    pw = (f.get("password") or "").strip() or base.get("password", "")
    api = (f.get("api_key") or "").strip() or base.get("api_key", "")
    data = {**base, "key": key, "company": f["company"], "name": f.get("name") or f"DHL {key}",
            "api_key": api, "user": (f.get("user") or "").strip() or base.get("user", ""), "password": pw,
            "sandbox": f.get("sandbox") == "ja",
            "billing_numbers": {p: f.get(f"bn_{p}").strip() for p in PRODUCT_KEYS if (f.get(f"bn_{p}") or "").strip()},
            "shipper": {"name1": f.get("s_name1", ""), "addressStreet": f.get("s_street", ""), "addressHouse": f.get("s_house", ""),
                        "postalCode": f.get("s_zip", ""), "city": f.get("s_city", ""), "country": "DEU", "email": f.get("s_email", ""),
                        "phone": f.get("s_phone", "")},
            "return_receiver": (f.get("return_receiver") or "").strip() or "deu",
            "product_domestic": f.get("product_domestic", "V01PAK"), "product_international": f.get("product_international", "V53WPAK"),
            "default_weight_g": int(f.get("default_weight_g") or 500), "packaging_weight_g": int(f.get("packaging_weight_g") or 50),
            "print_format": (f.get("print_format") or "").strip() or None, "send_email": f.get("send_email") == "ja"}
    with SessionLocal() as s:
        einst.put(cfg, s, f"dhl:{key}", data)
        einst.apply(cfg, s)
    return RedirectResponse(f"/einstellungen/dhl?key={quote(key)}&msg=" + quote("Gespeichert"), 303)


@app.post("/einstellungen/firma", dependencies=[Depends(auth)])
async def company_save(request: Request):
    f = await request.form()
    key = f["company"]
    c = next(x for x in cfg.companies if x.key == key)
    smtp_pw = (f.get("smtp_password") or "").strip() or einst.clean(c.smtp.get("password", ""))
    data = {"address": [l.strip() for l in (f.get("address") or "").splitlines() if l.strip()],
            "email": (f.get("email") or "").strip(),
            "invoice": {"street": f.get("street", "").strip(), "zip": f.get("zip", "").strip(), "city": f.get("city", "").strip(),
                        "vat_id": f.get("vat_id", "").strip(), "tax_number": f.get("tax_number", "").strip(),
                        "prefix": f.get("prefix", "RE-").strip() or "RE-", "oss": f.get("oss") == "ja",
                        "eori": f.get("eori", "").strip(), "lucid": f.get("lucid", "").strip(),
                        "dual_system": f.get("dual_system", "").strip(),
                        "warn_email": f.get("warn_email", "").strip(),
                        "pack_paper": max(int(f.get("pack_paper") or 0), 0),
                        "pack_plastic": max(int(f.get("pack_plastic") or 0), 0),
                        "footer": [l.strip() for l in (f.get("footer") or "").splitlines() if l.strip()]},
            "smtp": {"host": f.get("smtp_host", "").strip(), "port": int(f.get("smtp_port") or 587),
                     "user": f.get("smtp_user", "").strip(), "password": smtp_pw, "from": f.get("smtp_from", "").strip()},
            "datev": {"berater": f.get("berater", "").strip(), "mandant": f.get("mandant", "").strip(),
                      "skr": f.get("skr", "03"), "wj_beginn": f.get("wj_beginn", "0101").strip() or "0101"}}
    with SessionLocal() as s:
        einst.put(cfg, s, f"firma:{key}", data)
        einst.apply(cfg, s)
    msg = "Firmendaten gespeichert"
    if f.get("testmail"):
        try:
            from . import mailer
            mailer.send(cfg, key, c.email or data["smtp"]["from"], "Testmail Händler-ERP",
                        "Der Mailversand funktioniert.")
            msg += f" – Testmail an {c.email or data['smtp']['from']} gesendet"
        except Exception as e:
            msg = f"Fehler: Gespeichert, aber Testmail fehlgeschlagen – {e}"
    return RedirectResponse(f"/einstellungen?tab=firma&msg=" + quote(msg) + f"#{key}", 303)


@app.post("/einstellungen/shop", dependencies=[Depends(auth)])
async def shop_settings_save(request: Request):
    f = await request.form()
    key = f["shop"]
    if not any(x.key == key for x in cfg.shops):
        raise HTTPException(404)
    packs = {"1": 0}
    for n in (2, 3, 5, 6, 10, 12, 15, 20):
        if f.get(f"pack_{n}") == "ja":
            try:
                packs[str(n)] = max(0, min(int(f.get(f"rabatt_{n}") or 0), 60))
            except ValueError:
                packs[str(n)] = 0
    color = f.get("color", "")
    data = {"delivery_time": (f.get("delivery_time") or "1–3 Werktage").strip()[:60], "packs": packs,
            "google_verification": re.sub(r"[^A-Za-z0-9_\-]", "", f.get("google_verification", ""))[:100]}
    if re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        data["color"] = color
    with SessionLocal() as s:
        einst.put(cfg, s, f"shop:{key}", {**(einst.get(cfg, s, f"shop:{key}") or {}), **data})
        einst.apply(cfg, s)
    return RedirectResponse("/einstellungen?tab=shop&msg=" + quote("Gespeichert"), 303)


@app.get("/protokoll", response_class=HTMLResponse, dependencies=[Depends(auth)])
def activity_page(request: Request, benutzer: str = ""):
    with SessionLocal() as s:
        stmt = select(ActivityLog).order_by(ActivityLog.id.desc()).limit(500)
        if benutzer:
            stmt = stmt.where(ActivityLog.user == benutzer)
        rows = s.scalars(stmt).all()
        users = sorted(u for (u,) in s.execute(select(ActivityLog.user).distinct()).all())
    return render(request, "protokoll.html", rows=rows, users=users, benutzer=benutzer, online=protokoll.online())


@app.get("/datenschutz", response_class=HTMLResponse, dependencies=[Depends(auth)])
def privacy_page(request: Request, q: str = "", msg: str = ""):
    orders, error = [], ""
    if q:
        with SessionLocal() as s:
            try:
                orders = datenschutz.search(s, q)
            except datenschutz.DatenschutzError as e:
                error = str(e)
    return render(request, "datenschutz.html", q=q, orders=orders, msg=error or msg, msg_err=bool(error))


@app.get("/datenschutz/auskunft", dependencies=[Depends(auth)])
def privacy_export(request: Request, q: str):
    import json as _json
    with SessionLocal() as s:
        try:
            data = datenschutz.export(s, datenschutz.search(s, q), q)
        except datenschutz.DatenschutzError as e:
            raise HTTPException(400, str(e))
        protokoll.add(s, request.state.user, "Kundenauskunft heruntergeladen", "/datenschutz/auskunft",
                      sicher.client_ip(request))
    return Response(_json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="auskunft.json"'})


@app.post("/datenschutz/loeschen", dependencies=[Depends(auth)])
def privacy_delete(order_id: int = Form(...), q: str = Form("")):
    with SessionLocal() as s:
        o = s.get(Order, order_id)
        if not o:
            raise HTTPException(404)
        try:
            datenschutz.anonymise(s, o)
            s.commit()
            msg = f"Kundendaten zu {o.external_id} gelöscht"
        except datenschutz.DatenschutzError as e:
            msg = str(e)
    return RedirectResponse(f"/datenschutz?q={quote(q)}&msg=" + quote(msg), 303)


@app.post("/einstellungen/benutzer", dependencies=[Depends(auth)])
async def users_save(request: Request):
    f = await request.form()
    name = re.sub(r"[^a-zA-Z0-9._-]", "", f.get("name", ""))[:40]
    with SessionLocal() as s:
        users = einst.get(cfg, s, "benutzer") or {}
        if f.get("zuruecksetzen") == "ja" and (name in users or name == cfg.web_user):
            anmeldung.reset(s, name)
            return RedirectResponse("/einstellungen?tab=benutzer&msg=" + quote(
                f"{name}: Authenticator wird beim nächsten Anmelden neu eingerichtet"), 303)
        if f.get("loeschen") == "ja":
            users.pop(name, None)
            anmeldung.reset(s, name)
            msg = f"Benutzer {name} gelöscht"
        else:
            pw = f.get("passwort", "")
            old = users.get(name)
            # bei bestehenden Benutzern darf das Passwort leer bleiben (nur Rechte ändern)
            if not name or name == cfg.web_user or (len(pw) < 10 and not (old and not pw)):
                return RedirectResponse("/einstellungen?tab=benutzer&msg=" + quote(
                    "Fehler: Name angeben (nicht der Admin-Name) und Passwort mit mindestens 10 Zeichen"), 303)
            entry = dict(old or {})
            if pw:
                salt = secrets.token_bytes(16)
                entry.update(salt=salt.hex(), hash=_pw_hash(pw, salt))
            entry["role"] = "admin" if f.get("rolle") == "admin" else "lager"
            entry["rights"] = [k for k, _ in rechte.BEREICHE if f.get(f"recht_{k}") == "ja"]
            users[name] = entry
            msg = f"Benutzer {name} gespeichert"
        einst.put(cfg, s, "benutzer", users)
    return RedirectResponse("/einstellungen?tab=benutzer&msg=" + quote(msg), 303)


@app.post("/einstellungen/mailvorlage", dependencies=[Depends(auth)])
async def mail_template_save(request: Request):
    from . import kundenmail
    from .models import MailTemplate
    f = await request.form()
    key, company = f.get("key", ""), f.get("company", "")
    if key not in kundenmail.DEFAULTS or not any(c.key == company for c in cfg.companies):
        raise HTTPException(404)
    with SessionLocal() as s:
        t = s.get(MailTemplate, (company, key)) or MailTemplate(company_key=company, key=key)
        t.subject, t.body, t.auto = (f.get("subject") or "")[:300], f.get("body") or "", f.get("auto") == "ja"
        s.merge(t)
        s.commit()
    return RedirectResponse("/einstellungen?tab=mails&msg=" + quote("Vorlage gespeichert"), 303)


@app.post("/einstellungen/kategorietext", dependencies=[Depends(auth)])
async def category_text_save(request: Request):
    f = await request.form()
    sh = next((x for x in cfg.shops if x.key == f.get("shop")), None)
    slug = f.get("slug", "")
    if not sh or not re.fullmatch(r"(kategorie|marke)-[a-z0-9-]{1,90}", slug):
        raise HTTPException(404)
    with SessionLocal() as s:
        pg = s.get(ShopPage, (sh.key, slug)) or ShopPage(shop_key=sh.key, slug=slug)
        pg.title, pg.body = (f.get("intro") or "").strip()[:200], f.get("text") or ""
        s.merge(pg)
        s.commit()
    return RedirectResponse("/einstellungen?tab=shop&msg=" + quote("Text gespeichert"), 303)


@app.post("/einstellungen/texte", dependencies=[Depends(auth)])
async def shop_texts_upload(request: Request):
    from . import shop as laden
    f = await request.form()
    sh = next((x for x in cfg.shops if x.key == f.get("shop")), None)
    if not sh:
        raise HTTPException(404)
    try:
        data = json.loads((await f["datei"].read(5_000_000)).decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, KeyError, AttributeError):
        return RedirectResponse("/einstellungen?tab=shop&msg=" + quote("Fehler: keine gültige JSON-Datei"), 303)
    with SessionLocal() as s:
        company = s.scalar(select(Company).where(Company.key == sh.company))
        res = laden.apply_texts(s, company.id, data, sh.key)
    msg = f"{res['products']} Produkte mit neuen Texten, {res['pages']} Kategorie-/Markentexte, {res['hidden']} Varianten ausgeblendet"
    return RedirectResponse("/einstellungen?tab=shop&msg=" + quote(msg), 303)


@app.post("/einstellungen/zahlung", dependencies=[Depends(auth)])
async def payment_save(request: Request):
    f = await request.form()
    key = f["shop"]
    sh = next(x for x in cfg.shops if x.key == key)
    old = sh.payments or {}
    pay = {}
    if f.get("vorkasse") == "ja":
        pay["vorkasse"] = {k: f.get(f"vk_{k}", "").strip() for k in ("holder", "iban", "bic", "bank")}
    if f.get("paypal") == "ja":
        pay["paypal"] = {"client_id": f.get("pp_client_id", "").strip(),
                         "secret": (f.get("pp_secret") or "").strip() or einst.clean((old.get("paypal") or {}).get("secret", "")),
                         "sandbox": f.get("pp_sandbox") == "ja"}
    if f.get("stripe") == "ja":
        pay["stripe"] = {"secret_key": (f.get("st_secret_key") or "").strip()
                         or einst.clean((old.get("stripe") or {}).get("secret_key", ""))}
    if not pay:
        return RedirectResponse("/einstellungen?tab=zahlung&msg=" + quote("Fehler: Mindestens eine Zahlungsart einschalten"), 303)
    missing = [n for n, v in [("IBAN", pay.get("vorkasse", {}).get("iban", "x")), ("PayPal Secret", pay.get("paypal", {}).get("secret", "x")),
                              ("Stripe Key", pay.get("stripe", {}).get("secret_key", "x"))] if not v]
    with SessionLocal() as s:
        einst.put(cfg, s, f"zahlung:{key}", pay)
        einst.apply(cfg, s)
    msg = "Zahlungsarten gespeichert" + (f" – es fehlt noch: {', '.join(missing)}" if missing else "")
    return RedirectResponse("/einstellungen?tab=zahlung&msg=" + quote(msg), 303)
