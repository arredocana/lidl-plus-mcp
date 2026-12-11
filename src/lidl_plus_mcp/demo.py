"""Invented examples. They do not describe an actual store or account."""
from datetime import datetime, timedelta

from .location import rank_stores
from .offers import MADRID

STORE_ID = "DEMO01"
RECEIPT_ID = "demo-receipt-1"


class DemoSource:
    mode = "demo"

    def stores(self, postal_code):
        centers = {"28001": (40.4, -3.7), "28002": (40.41, -3.7)}
        center = centers.get(postal_code)
        if center is None:
            return []
        return rank_stores(center, [{
            "storeKey": STORE_ID, "name": "Example Market", "address": "1 Sample Street",
            "province": "Example Region", "postalCode": "28001",
            "location": {"latitude": 40.41, "longitude": -3.7},
        }])

    def nearest(self, postal_code):
        stores = self.stores(postal_code)
        return stores[0] if stores else None

    def offers(self, store_id):
        if store_id != STORE_ID:
            return [], False
        today = datetime.now(MADRID).date()
        return [{
            "external_id": "demo-offer-1", "name": "Ground Coffee", "scope": store_id,
            "starts": (today - timedelta(days=1)).isoformat(),
            "ends": (today + timedelta(days=5)).isoformat(),
            "pack_cents": 349, "original_cents": 449, "currency": "EUR",
            "loyalty": True, "coupon": False, "conditions": "Loyalty card required.",
            "references": {"productIds": ["000101"]},
            "url": "https://example.invalid/offers/ground-coffee",
        }], False

    def receipts(self):
        yield self.receipt(RECEIPT_ID)["purchase"]["summary"]

    def receipt(self, receipt_id):
        if receipt_id != RECEIPT_ID:
            raise LookupError("Receipt not found.")
        summary = {
            "id": receipt_id, "date": datetime.now(MADRID).date().isoformat(),
            "store": {"id": STORE_ID, "name": "Example Market"}, "paid_cents": 399, "currency": "EUR",
        }
        return {"purchase": {"summary": summary, "items": [{
            "name": "Ground Coffee", "article_id": "000101", "quantity": "1",
            "unit_price_cents": 449, "discount_cents": 50, "paid_cents": 399,
        }]}, "refunds": []}

    def coupons(self, store_id):
        if store_id != STORE_ID:
            return []
        today = datetime.now(MADRID).date()
        return [{
            "id": "demo-coupon-1", "title": "50 cents off ground coffee", "activated": False,
            "starts": today.isoformat(), "ends": (today + timedelta(days=7)).isoformat(),
            "description": "One per account, in store only.", "article_ids": ["000101"],
        }]
