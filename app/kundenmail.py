"""Kunden-Mails mit Vorlagen (je Firma bearbeitbar) – wie die E-Mail-Vorlagen in Billbee."""
import logging
import re

from sqlalchemy import select

from . import mailer
from .config import Config
from .models import MailLog, MailTemplate, Order

log = logging.getLogger("kundenmail")

# Schlüssel -> (Bezeichnung, Betreff, Text, standardmäßig automatisch)
DEFAULTS = {
    "versand": ("Versandbestätigung", "Ihre Bestellung {bestellnummer} ist unterwegs",
                "Guten Tag {name},\n\nIhre Bestellung {bestellnummer} wurde heute an DHL übergeben.\n"
                "Sendungsnummer: {tracking}\nSendung verfolgen: {tracking_link}\n\n"
                "Vielen Dank für Ihren Einkauf!\n\nFreundliche Grüße\n{firma}", False),
    "retoure_eingang": ("Retoure eingegangen", "Ihre Rücksendung zu Bestellung {bestellnummer} ist angekommen",
                        "Guten Tag {name},\n\nIhre Rücksendung zur Bestellung {bestellnummer} ist bei uns eingegangen. "
                        "Wir prüfen die Ware und melden uns, sobald die Erstattung veranlasst ist.\n\n"
                        "Freundliche Grüße\n{firma}", True),
    "erstattung": ("Erstattung veranlasst", "Erstattung zu Ihrer Bestellung {bestellnummer}",
                   "Guten Tag {name},\n\nfür Ihre Bestellung {bestellnummer} haben wir {betrag} erstattet. "
                   "Je nach Zahlungsart kann es einige Tage dauern, bis der Betrag auf Ihrem Konto ist.\n\n"
                   "Freundliche Grüße\n{firma}", True),
    "verzoegerung": ("Lieferverzögerung", "Kleine Verzögerung bei Ihrer Bestellung {bestellnummer}",
                     "Guten Tag {name},\n\nleider verzögert sich der Versand Ihrer Bestellung {bestellnummer} um wenige Tage. "
                     "Wir bitten um Entschuldigung und versenden so schnell wie möglich.\n\n"
                     "Freundliche Grüße\n{firma}", False),
    "bewertung": ("Bitte um Bewertung", "Wie gefallen Ihnen Ihre Socken?",
                  "Guten Tag {name},\n\nwir hoffen, Ihre Bestellung {bestellnummer} ist gut angekommen. "
                  "Über eine kurze Bewertung würden wir uns sehr freuen.\n\nFreundliche Grüße\n{firma}", False),
}
PLACEHOLDERS = ["{name}", "{bestellnummer}", "{tracking}", "{tracking_link}", "{betrag}", "{firma}", "{datum}"]
# Marktplätze untersagen eigene Werbe-/Bewertungsmails bzw. verlangen ihr eigenes Nachrichtensystem
NO_DIRECT_MAIL = {"amazon", "otto", "temu"}


def template(s, company_key: str, key: str) -> MailTemplate:
    t = s.get(MailTemplate, (company_key, key))
    if t:
        return t
    label, subj, body, auto = DEFAULTS[key]
    return MailTemplate(company_key=company_key, key=key, subject=subj, body=body, auto=auto)


def render(text: str, values: dict) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), text)


def values_for(cfg: Config, o: Order, extra: dict | None = None) -> dict:
    from .shipping.service import _public_tracking_url
    cc = next((c for c in cfg.companies if c.key == o.company.key), None) if o.company else None
    v = {"name": o.buyer_name or o.ship_name or "Kundin, Kunde", "bestellnummer": o.external_id,
         "tracking": o.tracking_number or "", "tracking_link": _public_tracking_url(cfg, o) if o.tracking_number else "",
         "firma": cc.name if cc else "", "datum": o.order_date.strftime("%d.%m.%Y") if o.order_date else "", "betrag": ""}
    v.update(extra or {})
    return v


def send(cfg: Config, s, o: Order, key: str, extra: dict | None = None, only_auto: bool = False) -> str:
    """Sendet eine Vorlage an den Kunden. Gibt eine kurze Meldung zurück; Fehler werden protokolliert."""
    if key not in DEFAULTS:
        return f"Unbekannte Vorlage {key}"
    t = template(s, o.company.key, key)
    if only_auto and not t.auto:
        return ""
    if o.channel in NO_DIRECT_MAIL:
        return f"{o.external_id}: Kunden-Mails bei {o.channel} nur über das Nachrichtensystem des Marktplatzes"
    to = (o.buyer_email or "").strip()
    if not to or "@" not in to:
        return f"{o.external_id}: keine E-Mail-Adresse"
    vals = values_for(cfg, o, extra)
    subject, body = render(t.subject, vals), render(t.body, vals)
    entry = MailLog(order_id=o.id, template=key, to=to, subject=subject[:300])
    try:
        mailer.send(cfg, o.company.key, to, subject, body)
        msg = f"{o.external_id}: Mail „{DEFAULTS[key][0]}“ gesendet"
    except Exception as e:  # noqa: BLE001
        entry.error = str(e)[:2000]
        msg = f"{o.external_id}: Mail nicht gesendet – {e}"
        log.warning(msg)
    s.add(entry)
    s.commit()
    return msg


def log_for(s, order_id: int) -> list[MailLog]:
    return s.scalars(select(MailLog).where(MailLog.order_id == order_id).order_by(MailLog.sent_at.desc())).all()
