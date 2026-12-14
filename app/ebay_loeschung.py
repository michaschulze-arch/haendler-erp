"""eBay „Marketplace Account Deletion“: Prüfanfrage beantworten und gemeldete Kontolöschungen speichern.
Token und Adresse kommen aus der .env (EBAY_VERIFICATION_TOKEN, EBAY_ENDPOINT_URL), nie aus dem Repository."""
import hashlib
import json
import logging
import os
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .db import SessionLocal
from .models import EbayKontoloeschung

router = APIRouter()
log = logging.getLogger("erp.ebay")


def ebay_challenge_response(challenge_code: str, token: str, endpoint: str) -> str:
    return hashlib.sha256((challenge_code + token + endpoint).encode("utf-8")).hexdigest()


def env() -> tuple[str, str]:
    return (os.environ.get("EBAY_VERIFICATION_TOKEN") or os.environ.get("VERIFICATION_TOKEN") or "",
            os.environ.get("EBAY_ENDPOINT_URL") or os.environ.get("ENDPOINT_URL") or "")


@router.get("/ebay/konto-loeschung")
def ebay_deletion_challenge(challenge_code: str = ""):
    """eBay prüft den Endpunkt: challengeResponse = SHA-256(challenge_code + Token + Endpunkt-URL)."""
    if not challenge_code:
        return Response("ok", media_type="text/plain")
    token, endpoint = env()
    if not token or not endpoint:
        log.error("eBay-Kontolöschung: EBAY_VERIFICATION_TOKEN oder EBAY_ENDPOINT_URL fehlt in der .env")
        raise HTTPException(503, "nicht eingerichtet")
    return JSONResponse({"challengeResponse": ebay_challenge_response(challenge_code, token, endpoint)})


@router.post("/ebay/konto-loeschung")
async def ebay_deletion_notice(request: Request):
    """eBay meldet: ein Käufer hat sein eBay-Konto gelöscht. Gespeichert werden nur Zeitpunkt, Nutzer-ID und
    Nutzername, damit seine Daten gelöscht werden können. Antwort immer 204, Fehler werden protokolliert."""
    try:
        data = json.loads((await request.body())[:100_000] or b"{}")["notification"]["data"]
        uid = re.sub(r"[^A-Za-z0-9_.-]", "", str(data.get("userId", "")))[:100]
        name = re.sub(r"[^A-Za-z0-9_.-]", "", str(data.get("username", "")))[:100]
        with SessionLocal() as s:
            s.add(EbayKontoloeschung(user_id=uid, username=name))
            s.commit()
    except Exception:
        log.exception("eBay-Kontolöschung konnte nicht gespeichert werden")
    return Response(status_code=204)
