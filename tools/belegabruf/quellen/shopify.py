"""Shopify Admin GraphQL: Bestellungen des Monats, Erstattungen im Monat und Shopify-Payments-Auszahlungen."""
import time

from .common import Monat, anfrage, parse_iso, schreibe_csv

VERSION = "2025-10"

BESTELLUNGEN = """
query($q:String!, $after:String){
  orders(first:100, after:$after, query:$q, sortKey:CREATED_AT){
    pageInfo{hasNextPage endCursor}
    nodes{
      name createdAt cancelledAt displayFinancialStatus currencyCode taxesIncluded
      paymentGatewayNames
      totalPriceSet{shopMoney{amount}} subtotalPriceSet{shopMoney{amount}}
      totalTaxSet{shopMoney{amount}} totalShippingPriceSet{shopMoney{amount}}
      totalDiscountsSet{shopMoney{amount}} totalRefundedSet{shopMoney{amount}}
      taxLines{title rate priceSet{shopMoney{amount}}}
      shippingAddress{countryCodeV2} billingAddress{countryCodeV2}
    }
  }
}"""

ERSTATTUNGEN = """
query($q:String!, $after:String){
  orders(first:100, after:$after, query:$q){
    pageInfo{hasNextPage endCursor}
    nodes{
      name createdAt currencyCode
      refunds{ createdAt note totalRefundedSet{shopMoney{amount}} }
    }
  }
}"""

AUSZAHLUNGEN = """
query($q:String!, $after:String){
  shopifyPaymentsAccount{
    payouts(first:50, after:$after, query:$q){
      pageInfo{hasNextPage endCursor}
      nodes{
        legacyResourceId issuedAt status transactionType net{amount currencyCode}
        summary{
          chargesGross{amount} chargesFee{amount}
          refundsFeeGross{amount} refundsFee{amount}
          adjustmentsGross{amount} adjustmentsFee{amount}
          reservedFundsGross{amount} reservedFundsFee{amount}
          retriedPayoutsGross{amount} retriedPayoutsFee{amount}
          advanceGross{amount} advanceFees{amount}
        }
      }
    }
  }
}"""


class Shop:
    def __init__(self, konto: dict):
        self.k = konto
        self.domain = konto["shop"].replace("https://", "").strip("/")
        self._token = konto.get("access_token")

    def token(self) -> str:
        if not self._token:  # App aus dem Dev Dashboard: Client-Credentials-Verfahren
            r = anfrage("POST", f"https://{self.domain}/admin/oauth/access_token", data={
                "grant_type": "client_credentials",
                "client_id": self.k["client_id"],
                "client_secret": self.k["client_secret"],
            })
            self._token = r.json()["access_token"]
        return self._token

    def gql(self, query: str, variablen: dict) -> dict:
        r = anfrage("POST", f"https://{self.domain}/admin/api/{VERSION}/graphql.json",
                    headers={"X-Shopify-Access-Token": self.token(), "Content-Type": "application/json"},
                    json={"query": query, "variables": variablen}).json()
        if r.get("errors"):
            if any(e.get("extensions", {}).get("code") == "THROTTLED" for e in r["errors"]):
                time.sleep(5)
                return self.gql(query, variablen)
            raise RuntimeError(f"Shopify GraphQL: {r['errors']}")
        return r["data"]

    def alle(self, query, q, pfad):
        nach, knoten = None, []
        while True:
            d = self.gql(query, {"q": q, "after": nach})
            for teil in pfad:
                d = d[teil] if d else None
            if d is None:
                return knoten
            knoten += d["nodes"]
            if not d["pageInfo"]["hasNextPage"]:
                return knoten
            nach = d["pageInfo"]["endCursor"]


def _b(x):
    return (x or {}).get("shopMoney", {}).get("amount", "")


def test(konto: dict) -> str:
    Shop(konto).gql("{shop{name}}", {})
    return "Anmeldung ok"


def abrufen(konto: dict, monat: Monat, ziel) -> list[str]:
    shop = Shop(konto)
    von, bis = Monat.iso_z(monat.start), Monat.iso_z(monat.ende)
    erg = []

    best = shop.alle(BESTELLUNGEN, f"created_at:>='{von}' AND created_at:<'{bis}'", ["orders"])
    zeilen = [{
        "Name": o["name"], "Created at": o["createdAt"], "Cancelled at": o["cancelledAt"] or "",
        "Financial Status": o["displayFinancialStatus"], "Currency": o["currencyCode"],
        "Subtotal": _b(o["subtotalPriceSet"]), "Shipping": _b(o["totalShippingPriceSet"]),
        "Discount Amount": _b(o["totalDiscountsSet"]), "Taxes": _b(o["totalTaxSet"]),
        "Total": _b(o["totalPriceSet"]), "Refunded Amount": _b(o["totalRefundedSet"]),
        "Taxes Included": o["taxesIncluded"],
        "Tax Lines": " | ".join(f"{t['title']} {float(t['rate']) * 100:g}% {_b(t['priceSet'])}" for t in o["taxLines"]),
        "Shipping Country": (o["shippingAddress"] or {}).get("countryCodeV2", ""),
        "Billing Country": (o["billingAddress"] or {}).get("countryCodeV2", ""),
        "Payment Method": ", ".join(o["paymentGatewayNames"]),
    } for o in best]
    schreibe_csv(ziel / f"Shopify_Bestellungen_{monat.label}.csv", zeilen)
    erg.append(f"{len(zeilen)} Bestellungen")

    # Erstattungen, die im Monat gebucht wurden (auch zu älteren Bestellungen)
    geaendert = shop.alle(ERSTATTUNGEN, f"updated_at:>='{von}'", ["orders"])
    erst = []
    for o in geaendert:
        for r in o["refunds"]:
            if monat.enthaelt(parse_iso(r["createdAt"])):
                erst.append({"Name": o["name"], "Order created at": o["createdAt"],
                             "Refund created at": r["createdAt"], "Currency": o["currencyCode"],
                             "Refunded": _b(r["totalRefundedSet"]), "Note": r["note"] or ""})
    schreibe_csv(ziel / f"Shopify_Erstattungen_{monat.label}.csv", erst)
    erg.append(f"{len(erst)} Erstattungen")

    if konto.get("shopify_payments", True):
        aus = shop.alle(AUSZAHLUNGEN, f"issued_at:>='{von}' AND issued_at:<'{bis}'",
                        ["shopifyPaymentsAccount", "payouts"])
        aus = [p for p in aus if monat.enthaelt(parse_iso(p["issuedAt"]))]
        zeilen = []
        for p in aus:
            z = {"Payout ID": p["legacyResourceId"], "Issued at": p["issuedAt"], "Status": p["status"],
                 "Type": p["transactionType"], "Net": p["net"]["amount"], "Currency": p["net"]["currencyCode"]}
            for k, v in p["summary"].items():
                z[k] = v["amount"]
            zeilen.append(z)
        schreibe_csv(ziel / f"ShopifyPayments_Auszahlungen_{monat.label}.csv", zeilen)
        erg.append(f"{len(zeilen)} Auszahlungen")
    return erg
