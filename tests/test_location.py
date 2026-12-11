from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import httpx

from lidl_plus_mcp.live import LiveSource
from lidl_plus_mcp.location import POSTAL_ARCHIVE
from lidl_plus_mcp.offers.lidl import STORES


class LocationTests(TestCase):
    def test_live_resolves_nearest_store_across_postal_boundaries(self):
        requests = []
        postal_data = BytesIO()
        with ZipFile(postal_data, "w") as archive:
            archive.writestr("ES.txt", "ES\t28001\tExample\t\t\t\t\t\t\t40.4\t-3.7\t4\n")

        def respond(request):
            requests.append(str(request.url))
            if str(request.url) == POSTAL_ARCHIVE:
                return httpx.Response(200, content=postal_data.getvalue())
            if str(request.url) == STORES:
                return httpx.Response(200, json=[
                    {"storeKey": "ES1000", "name": "Same postal code", "postalCode": "28001",
                     "location": {"latitude": 40.42, "longitude": -3.7}},
                    {"storeKey": "ES2000", "name": "Closer store", "postalCode": "28002",
                     "location": {"latitude": 40.401, "longitude": -3.7}},
                ])
            raise AssertionError("Unexpected network request.")

        real_client = httpx.Client
        with patch("lidl_plus_mcp.live.httpx.Client",
                   side_effect=lambda **_: real_client(transport=httpx.MockTransport(respond))):
            stores = LiveSource().stores("28001")
        store = stores[0]
        self.assertEqual([row["code"] for row in stores], ["ES2000", "ES1000"])
        self.assertEqual(store["postal_code"], "28002")
        self.assertEqual(store["code"], "ES2000")
        self.assertAlmostEqual(store["distance_km"], 0.11)
        self.assertEqual(requests, [POSTAL_ARCHIVE, STORES])
