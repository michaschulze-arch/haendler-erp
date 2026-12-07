"""E-Mail-Versand über den SMTP-Server der jeweiligen Firma (config.yaml → smtp)."""
import smtplib
import ssl
from email.message import EmailMessage

from .config import Config


class MailError(Exception):
    pass


def send(cfg: Config, company_key: str, to: str, subject: str, text: str,
         attachments: list[tuple[str, bytes, str]] | None = None, reply_to: str = "", bcc: str = ""):
    cc = next((c for c in cfg.companies if c.key == company_key), None)
    smtp = (cc.smtp if cc else {}) or {}
    if not smtp.get("host"):
        raise MailError(f"Für {cc.name if cc else company_key} ist kein Mailversand (smtp) eingetragen")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, smtp.get("from", cc.email), to
    if reply_to or cc.email:
        msg["Reply-To"] = reply_to or cc.email
    if bcc:
        msg["Bcc"] = bcc
    msg.set_content(text)
    for name, data, mime in attachments or []:
        main, sub = mime.split("/")
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    port = int(smtp.get("port", 587))
    ctx = ssl.create_default_context()
    server = (smtplib.SMTP_SSL(smtp["host"], port, context=ctx, timeout=30) if smtp.get("ssl") or port == 465
              else smtplib.SMTP(smtp["host"], port, timeout=30))
    with server:
        if not isinstance(server, smtplib.SMTP_SSL):
            server.starttls(context=ctx)
        if smtp.get("user"):
            server.login(smtp["user"], smtp["password"])
        server.send_message(msg)
