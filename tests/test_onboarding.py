from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lidl_plus_mcp.live import LiveSource
from lidl_plus_mcp.location import PreferredStore
from lidl_plus_mcp.server import create_server
from lidl_plus_mcp.storage import CredentialStore


class OnboardingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def server(self):
        source = LiveSource(CredentialStore(self.directory))
        return create_server(source, PreferredStore("live", self.directory))

    async def call(self, server, name, arguments=None):
        _, structured = await server.call_tool(name, arguments or {})
        return structured

    async def save_store(self, server):
        store = {"code": "ES1000", "label": "Example Market", "address": "Sample Street", "distance_km": 0.6}
        with patch.object(LiveSource, "nearest", return_value=store):
            return await self.call(server, "set_preferred_store", {"postal_code": "28001"})

    async def test_optional_offer_is_available_only_once_across_clients(self):
        first = self.server()
        before = await self.call(first, "offer_lidl_plus_link")
        self.assertEqual(before["status"], "postal_code_required")
        saved = await self.save_store(first)
        self.assertTrue(saved["account_link_offer_pending"])
        offer = await self.call(first, "offer_lidl_plus_link")
        self.assertEqual(offer["status"], "offer_available")
        self.assertTrue(offer["optional"])
        self.assertEqual(offer["login_command"], "lidl-plus-mcp login")

        second = self.server()
        self.assertEqual((await self.call(second, "offer_lidl_plus_link"))["status"], "offer_already_shown")
        self.assertFalse((await self.save_store(second))["account_link_offer_pending"])
        with patch.object(LiveSource, "offers", return_value=([], False)):
            offers = await self.call(second, "search_offers")
        self.assertEqual(offers["store_id"], "ES1000")
        self.assertFalse(offers["account_link_offer_pending"])
        self.assertIsNone(CredentialStore(self.directory).read())

    async def test_offer_search_matches_with_or_without_accents(self):
        offer = {
            "external_id": "test-offer", "name": "Café molido", "scope": "ES1000",
            "starts": "2026-02-01", "ends": "2026-02-28", "pack_cents": 349,
            "currency": "EUR", "url": "https://example.invalid/coffee",
        }
        arguments = {"store_id": "ES1000", "date": "2026-02-10"}
        with patch.object(LiveSource, "offers", return_value=([offer], False)):
            server = self.server()
            for query in ("cafe", "café", "CAFÉ", "tea"):
                with self.subTest(query=query):
                    result = await self.call(server, "search_offers", {**arguments, "query": query})
                    self.assertEqual(len(result["items"]), 0 if query == "tea" else 1)
        self.assertIsNone(PreferredStore("live", self.directory).read())

    async def test_existing_session_suppresses_offer_and_is_reused(self):
        first = self.server()
        await self.save_store(first)
        credentials = CredentialStore(self.directory)
        with credentials.lock():
            credentials.save("fixture-session")
        second = self.server()
        state = await self.call(second, "offer_lidl_plus_link")
        self.assertEqual(state["status"], "session_saved")
        self.assertNotIn("fixture-session", str(state))

        def fetch(saved, store_id):
            self.assertEqual(saved.read(), "fixture-session")
            self.assertEqual(store_id, "ES1000")
            return [{"id": "test-coupon"}]

        with patch("lidl_plus_mcp.live.fetch", side_effect=fetch):
            coupons = await self.call(second, "list_coupons")
        self.assertEqual(coupons["items"], [{"id": "test-coupon"}])
