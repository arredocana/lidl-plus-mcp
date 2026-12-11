from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from lidl_plus_mcp.lidl import client
from lidl_plus_mcp.live import LiveSource, finish_login
from lidl_plus_mcp.offers import MADRID, lidl
from lidl_plus_mcp.storage import CredentialStore


def raw_ticket():
    return {
        "id": "test-ticket", "date": "2026-02-01T22:00:00+00:00",
        "totalAmount": "3.99", "store": {"id": "ES1000", "name": "Example Market"},
        "items": [{"name": "Coffee", "codeInput": "000101", "amount": "3.99", "quantity": "1"}],
        "htmlPrintedReceipt": "<span>Example receipt</span>",
        "returnedHtmlTickets": [{
            "ticketId": "test-refund", "date": "2026-02-02",
            "htmlPrintedReceipt": (
                '<span id="purchase_summary_0">TOTAL -3,99</span>'
                '<span id="purchase_list_line_0" class="article" data-art-id="000101" '
                'data-art-quantity="-1" data-art-unit-price="3,99" data-tax-type="B" '
                'data-art-description="Coffee">-3,99</span>'
            ),
        }],
    }


class LiveTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.credentials = CredentialStore(Path(directory.name))
        self.source = LiveSource(self.credentials)

    def test_login_validates_state_and_persists_encrypted_session(self):
        redirect = "com.lidlplus.app://callback?code=test-code&state=state"
        with patch.object(client, "exchange", return_value={"refresh_token": "fixture-token"}) as exchange:
            with self.assertRaises(ValueError):
                finish_login(redirect, "verifier", "wrong", self.credentials)
            exchange.assert_not_called()
            finish_login(redirect, "verifier", "state", self.credentials)
        self.assertEqual(self.credentials.read(), "fixture-token")
        self.assertNotIn(b"fixture-token", self.credentials.token_path.read_bytes())

    def test_receipt_pagination_rotation_and_refund(self):
        with self.credentials.lock():
            self.credentials.save("initial-token")
        first = {"id": "test-ticket", "date": "2026-02-01", "totalAmount": "3.99"}
        second = {"id": "next-ticket", "date": "2026-02-02", "totalAmount": "2.00"}
        responses = [{"tickets": [first], "totalCount": 2}, {"tickets": [second], "totalCount": 2}, raw_ticket()]
        with patch.object(client, "exchange", return_value={"refresh_token": "rotated", "access_token": "access"}):
            with patch.object(client, "request_json", side_effect=responses) as requests:
                summaries = list(self.source.receipts())
                details = self.source.receipt("test-ticket")
        self.assertIn("pageNumber=2", requests.call_args_list[1].args[0].full_url)
        self.assertEqual([row["paid_cents"] for row in summaries], [399, 200])
        self.assertEqual(self.credentials.read(), "rotated")
        self.assertEqual(details["purchase"]["items"][0]["article_id"], "000101")
        self.assertEqual(details["refunds"][0]["summary"]["paid_cents"], -399)

    def test_coupons_use_store_and_rotate(self):
        with self.credentials.lock():
            self.credentials.save("initial-token")
        payload = {"sections": [{"promotions": [{"id": "test-coupon", "title": "Coffee",
                                                    "isActivated": False, "articleIds": ["000101"]}]}]}
        with patch("lidl_plus_mcp.lidl.coupons.exchange", return_value={"refresh_token": "next", "access_token": "access"}):
            with patch("lidl_plus_mcp.lidl.coupons.request_json", return_value=payload) as request:
                coupons = self.source.coupons("ES1000")
        self.assertEqual(request.call_args.args[0].get_header("Store-id"), "ES1000")
        self.assertEqual(coupons[0]["article_ids"], ["000101"])
        self.assertEqual(self.credentials.read(), "next")

    def test_public_offers_keep_prices_and_partial_results(self):
        day = datetime.now(MADRID).date().isoformat()
        def handler(request):
            if str(request.url) == lidl.STORES:
                return httpx.Response(200, json=[{"storeKey": "ES1000", "province": "Example",
                                                  "postalCode": "28001", "name": "Market", "address": "Sample Street"}])
            if str(request.url).endswith("/ES1000/offers"):
                return httpx.Response(200, json={"totalOffers": 2, "offers": [{
                    "id": "offer-1", "title": "Ground Coffee", "productIds": ["000101"],
                    "offerType": "StoreSpecialPriceDiscount", "priceBox": {"largePartNumeric": "1.49"},
                    "startValidityDate": day, "endValidityDate": day,
                }]})
            return httpx.Response(200, text="<html></html>")
        real_client = httpx.Client
        with patch("lidl_plus_mcp.live.httpx.Client",
                   side_effect=lambda **_: real_client(transport=httpx.MockTransport(handler))):
            stores = self.source.stores("28001")
            offers, partial = self.source.offers("ES1000")
        self.assertEqual(stores[0]["code"], "ES1000")
        self.assertTrue(partial)
        self.assertEqual(offers[0]["pack_cents"], 149)
        self.assertEqual(offers[0]["references"]["productIds"], ["000101"])
