import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_demo_over_stdio(self):
        with tempfile.TemporaryDirectory() as temporary:
            # Windows asyncio uses a loopback socket pair internally.
            Path(temporary, "sitecustomize.py").write_text(
                "import os, sys\n"
                "from pathlib import Path\n"
                "import platformdirs\n"
                "platformdirs.user_data_path = lambda *a, **k: Path(os.environ['TEST_LIDL_DATA_DIR'])\n"
                "def blocked(event, args):\n"
                "    if event == 'socket.connect' and args[1][0] not in ('127.0.0.1', '::1'):\n"
                "        raise AssertionError('Network access in the offline demo')\n"
                "sys.addaudithook(blocked)\n",
                encoding="utf-8",
            )
            python_path = os.pathsep.join(filter(None, (temporary, os.environ.get("PYTHONPATH"))))
            config = StdioServerParameters(
                command=sys.executable, args=["-m", "lidl_plus_mcp.server", "serve"],
                env={"PYTHONPATH": python_path, "TEST_LIDL_DATA_DIR": temporary, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            async with stdio_client(config) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    self.assertEqual(len(tools), 7)
                    self.assertEqual({tool.name for tool in tools if not tool.annotations.readOnlyHint},
                                     {"set_preferred_store", "offer_lidl_plus_link"})
                    missing = await session.call_tool("search_offers", {"query": "coffee"})
                    self.assertEqual(missing.structuredContent["status"], "postal_code_required")
                    saved = await session.call_tool("set_preferred_store", {"postal_code": "28002"})
                    self.assertEqual(saved.structuredContent["items"][0]["code"], "DEMO01")
                    self.assertFalse(saved.structuredContent["account_link_offer_pending"])
                    unknown = await session.call_tool("set_preferred_store", {"postal_code": "00000"})
                    self.assertEqual(unknown.structuredContent["status"], "store_not_found")

                    async def call(name, arguments):
                        result = await session.call_tool(name, arguments)
                        self.assertFalse(result.isError, result)
                        self.assertEqual(result.structuredContent["mode"], "demo")
                        return result.structuredContent["items"][0]

                    store = await call("find_stores", {"postal_code": "28001"})
                    offer = await call("search_offers", {"query": "coffee"})
                    self.assertEqual(offer["price_cents"], 349)
                    summary = await call("list_receipts", {})
                    self.assertEqual(summary["paid_cents"], 399)
                    receipt = await call("get_receipt", {"receipt_id": summary["id"]})
                    self.assertEqual(receipt["purchase"]["items"][0]["article_id"], "000101")
                    coupon = await call("list_coupons", {"store_id": store["code"]})
                    self.assertFalse(coupon["activated"])
                    self.assertEqual(store["code"], "DEMO01")
                    invalid = await session.call_tool("search_offers", {"store_id": "../"})
                    self.assertTrue(invalid.isError)

            async with stdio_client(config) as (read, write):
                async with ClientSession(read, write) as fresh_client:
                    await fresh_client.initialize()
                    for name in ("search_offers", "list_coupons"):
                        result = await fresh_client.call_tool(name, {})
                        self.assertFalse(result.isError, result)
                        self.assertEqual(result.structuredContent["status"], "postal_code_required")
                        self.assertEqual(result.structuredContent["items"], [])
            self.assertEqual({path.name for path in Path(temporary).iterdir()}, {"sitecustomize.py"})
