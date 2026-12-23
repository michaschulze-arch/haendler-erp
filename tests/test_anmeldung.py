"""Anmeldung: zweiter Faktor, Sperren und HTML-Filter."""
import base64
from html.parser import HTMLParser

import pytest

from app import anmeldung
from app.security import clean_html, client_ip


def test_totp_nach_rfc_6238():
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert anmeldung.totp(secret, 59 // 30) == "287082"
    assert anmeldung.match_step(secret, "287082", now=59) == 1
    assert anmeldung.match_step(secret, "287082", after=1, now=59) is None  # nicht zweimal


@pytest.mark.parametrize("böse", ['<img src=x/onerror=alert(1)>', '<svg/onload=alert(1)>', '<a href="java&#9;script:alert(1)">x</a>',
                                  '<script>alert(1)</script>', '<img src="x"onerror=alert(1)>'])
def test_html_filter(böse):
    found = []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            found.append(tag)
            found.extend(k for k, _ in attrs if k.startswith("on"))
            found.extend("js" for k, v in attrs if k in ("href", "src") and "script" in "".join((v or "").split()).split(":")[0])

    P().feed(clean_html(böse))
    assert not {"script", "svg", "js", "onerror", "onload"} & set(found)


def test_vorgetaeuschte_ip_zaehlt_nicht():
    from types import SimpleNamespace as NS
    req = NS(client=NS(host="172.18.0.1"), headers={"x-real-ip": "6.6.6.6", "x-forwarded-for": "7.7.7.7, 203.0.113.9"})
    assert client_ip(req) == "203.0.113.9"


def test_anmeldung_mit_zweitem_faktor(tmp_path):
    import os
    import subprocess
    import sys
    (tmp_path / "config.yaml").write_text(
        'secret: "abc"\nweb: {user: admin, password: "ein-langes-passwort"}\ncompanies:\n  - {key: f, name: F}\n')
    code = r'''
import re, time
from fastapi.testclient import TestClient
from app.main import app
from app import anmeldung

def client():
    return TestClient(app, follow_redirects=False, headers={"origin": "http://testserver"})

pw = {"user": "admin", "password": "ein-langes-passwort"}
with client() as c:
    r = c.get("/bestellungen"); assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/bestellungen", auth=("admin", "ein-langes-passwort")).status_code == 303  # altes Verfahren ist zu
    r = c.post("/login", data=pw); assert r.status_code == 200 and "<svg" in r.text
    assert c.get("/bestellungen").status_code == 303                      # Passwort allein reicht nicht
    secret = re.search(r"<code>([A-Z2-7]{32})</code>", r.text).group(1)
    assert c.post("/login/code", data={"code": "000000x"}).status_code == 401
    r = c.post("/login/code", data={"code": anmeldung.totp(secret, int(time.time() // 30))})
    recovery = re.findall(r"<code>([0-9a-f]{8}-[0-9a-f]{8})</code>", r.text)
    assert len(recovery) == 8 and c.get("/bestellungen").status_code == 200
    stolen = c.cookies.get("erp_sitzung")
    assert c.post("/logout").status_code == 303
    c.cookies.set("erp_sitzung", stolen)
    assert c.get("/bestellungen").status_code == 303                      # nach Abmelden ungültig

    c.cookies.clear()
    c.post("/login", data=pw)
    assert c.post("/login/code", data={"code": recovery[0]}).status_code == 303
    assert c.get("/bestellungen").status_code == 200
    c.cookies.clear()
    c.post("/login", data=pw)
    assert c.post("/login/code", data={"code": recovery[0]}).status_code == 401   # Ersatzcode nur einmal
    for _ in range(12):
        r = c.post("/login/code", data={"code": "111111"})
    assert r.status_code == 429
print("OK")
'''
    env = {**os.environ, "ERP_CONFIG": str(tmp_path / "config.yaml"), "DATA_DIR": str(tmp_path),
           "DATABASE_URL": f"sqlite:///{tmp_path}/t.db", "PYTHONPATH": os.getcwd()}
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-3000:]
