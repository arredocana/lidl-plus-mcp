"""Query Lidl offers and authorized Lidl Plus account data."""
from datetime import datetime
import re
from urllib.parse import parse_qs, urlsplit

import httpx

from .lidl.client import LidlClient, REDIRECT, SessionExpired, TransportError, complete_login, tls_context
from .lidl.coupons import fetch
from .lidl.normalize import _normalize_store, parse_amount, parse_date
from .lidl.provider import documents
from .location import postal_center, rank_stores, store_summary
from .offers import MADRID
from .offers import lidl
from .storage import CredentialStore


def madrid_date(value):
    parsed = parse_date(value)
    if parsed is None:
        raise ValueError("Invalid receipt date.")
    instant = datetime.fromisoformat(parsed)
    if instant.tzinfo is not None:
        instant = instant.astimezone(MADRID)
    return instant.date().isoformat()


def ticket_summary(identifier, date, store, cents, currency="EUR"):
    if not identifier or cents is None:
        raise ValueError("Invalid receipt summary.")
    return {
        "id": str(identifier), "date": madrid_date(date), "paid_cents": cents, "currency": currency,
        "store": {"id": store["code"], "name": store["name"]},
    }


def ticket_document(receipt, taxes):
    return {
        "summary": ticket_summary(receipt["id"], receipt["date"], receipt["store"],
                                  receipt["total_cents"], receipt["currency"]),
        "items": [{
            "name": line["name"], "article_id": line["barcode"],
            "quantity": str(line["quantity"]) if line["quantity"] is not None else None,
            "unit_price_cents": line["unit_price_cents"],
            "discount_cents": line["discount_cents"], "paid_cents": line["net_cents"],
        } for line in receipt["items"]],
        "taxes": [{"group": group, "rate": rate, "net_cents": net, "tax_cents": tax, "gross_cents": gross}
                  for group, rate, net, tax, gross in taxes],
    }


class LiveSource:
    mode = "live"

    def __init__(self, credentials=None):
        self.credentials = credentials if credentials is not None else CredentialStore()
        self.tickets = LidlClient(self.credentials.read, self.credentials.save)

    def has_saved_session(self):
        with self.credentials.lock():
            try:
                return bool(self.credentials.read())
            except SessionExpired:
                return False

    def stores(self, postal_code):
        with httpx.Client(timeout=15, verify=tls_context()) as client:
            try:
                center = postal_center(client, postal_code)
            except (httpx.HTTPError, ValueError) as error:
                # A postal-data outage should not hide exact directory matches.
                exact = lidl.stores(client, postal_code)
                if exact:
                    return exact
                raise error
            stores = lidl.json_data(lidl.get(client, lidl.STORES))
        if center is not None:
            ranked = rank_stores(center, stores)
            if ranked:
                return ranked
        return [store_summary(store) for store in stores if store.get("postalCode") == postal_code][:5]

    def nearest(self, postal_code):
        stores = self.stores(postal_code)
        return stores[0] if stores and stores[0]["distance_km"] is not None else None

    def offers(self, store_id):
        # Resolve the selected store before applying any province-specific web price.
        with httpx.Client(timeout=15, verify=tls_context()) as client:
            stores = lidl.json_data(lidl.get(client, lidl.STORES))
            store = next((row for row in stores if row.get("storeKey") == store_id), None)
            if store is None:
                raise LookupError("Store not found.")
            snapshots = list(lidl.snapshots(client, store_id, store.get("province")))
        records = []
        for batch in snapshots:
            for row in batch.offers:
                if batch.scope != store_id and (
                    not store.get("province") or store["province"] not in row["provinces"]
                ):
                    continue
                records.append({**row, "scope": store_id if batch.scope == store_id else store["province"],
                                "scope_type": "store" if batch.scope == store_id else "province",
                                "url": row.get("url") or batch.url})
        return records, any(batch.partial for batch in snapshots)

    def receipts(self):
        with self.credentials.lock():
            for row in self.tickets.list_tickets():
                try:
                    yield ticket_summary(
                        row["id"], row.get("date") or row.get("ticketDate") or row.get("purchaseDate"),
                        _normalize_store(row), parse_amount(row.get("totalAmount")),
                    )
                except ValueError:
                    yield self._receipt(row["id"])["purchase"]["summary"]

    def receipt(self, receipt_id):
        with self.credentials.lock():
            return self._receipt(receipt_id)

    def _receipt(self, receipt_id):
        raw = self.tickets.ticket(receipt_id)
        purchase = None
        refunds = []
        for receipt, parent, taxes, _, _, _ in documents(raw):
            document = ticket_document(receipt, taxes)
            if parent:
                refunds.append(document)
            else:
                purchase = document
        if purchase is None:
            raise ValueError("Missing purchase document.")
        return {"purchase": purchase, "refunds": refunds}

    def coupons(self, store_id):
        if not re.fullmatch(r"ES[0-9]{1,10}", store_id):
            raise ValueError("Expected a store identifier from the Lidl store directory.")
        with self.credentials.lock():
            return fetch(self.credentials, store_id)


def finish_login(redirect, verifier, expected_state, credentials):
    returned = urlsplit(redirect)
    expected = urlsplit(REDIRECT)
    if (returned.scheme, returned.netloc, returned.path) != (expected.scheme, expected.netloc, expected.path):
        raise ValueError("Invalid Lidl authorization redirect.")
    parameters = parse_qs(returned.query)
    code = parameters.get("code", [])
    state = parameters.get("state", [])
    if len(code) != 1 or len(state) != 1 or "error" in parameters:
        raise ValueError("Missing or invalid Lidl authorization response.")
    with credentials.lock():
        response = complete_login(code[0], verifier, expected_state, state[0])
        token = response.get("refresh_token")
        if not isinstance(token, str) or not token:
            raise TransportError()
        credentials.save(token)
