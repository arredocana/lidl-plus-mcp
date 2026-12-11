from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from lidl_plus_mcp.browser_link import BrowserLink, allowed_request
from lidl_plus_mcp.live import LiveSource
from lidl_plus_mcp.location import PreferredStore
from lidl_plus_mcp.mcp_auth import ACCOUNT_SCOPE, AccountOAuth
from lidl_plus_mcp.server import create_server
from lidl_plus_mcp.storage import CredentialStore


class BrowserLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.credentials = CredentialStore(self.directory)
        self.origin = "https://lidl-mcp.example.test"
        self.oauth = AccountOAuth(self.origin, "https://issuer.example.test/realm",
                                  "https://issuer.example.test/keys", "fixture-account-owner")
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.signing_key.public_key(), as_dict=True)
        self.oauth.key_for = AsyncMock(return_value=jwk)
        self.link = BrowserLink(self.origin, self.credentials)
        self.headers = {"origin": self.origin}
        mcp = create_server(LiveSource(self.credentials), PreferredStore("live", self.directory),
                            browser_link=self.link, oauth=self.oauth)
        self.client = TestClient(self.link.app(mcp), base_url="http://127.0.0.1:8000")

    def issue(self, client="fixture-agent", **changes):
        now = int(time())
        claims = {"iss": self.oauth.issuer, "aud": self.oauth.resource, "sub": self.oauth.owner_subject,
                  "exp": now + 300, "iat": now, "scope": ACCOUNT_SCOPE, "client_id": client}
        return jwt.encode({**claims, **changes}, self.signing_key, algorithm="RS256",
                          headers={"kid": "fixture-signing-key", "typ": "at+jwt"})

    def initialize(self, authorization=None):
        headers = {"Accept": "application/json, text/event-stream"}
        if authorization:
            headers["Authorization"] = authorization
        return self.client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "test", "version": "1"}},
        })

    def test_account_tools_require_token_and_portal_keeps_links_out_of_requests(self):
        with self.client:
            missing = self.initialize()
            self.assertEqual(missing.status_code, 401)
            self.assertIn('resource_metadata="' + self.origin, missing.headers["WWW-Authenticate"])
            metadata = self.client.get("/.well-known/oauth-protected-resource/mcp").json()
            self.assertEqual(metadata["resource"], self.oauth.resource)
            self.assertEqual(metadata["authorization_servers"], [self.oauth.issuer])
            self.assertEqual(metadata["scopes_supported"], [ACCOUNT_SCOPE])
            self.assertEqual(self.initialize("Bearer another-test-token").status_code, 401)
            self.assertEqual(self.initialize("Bearer " + self.issue()).status_code, 200)
            listing = self.client.post("/mcp", headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer " + self.issue(),
                "MCP-Protocol-Version": "2025-11-25",
            }, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertEqual(listing.status_code, 200)
            self.assertTrue({"begin_account_link", "check_account_link", "list_coupons", "list_receipts"} <= {
                tool["name"] for tool in listing.json()["result"]["tools"]
            })
            portal = self.client.get("/link")
            self.assertEqual(portal.headers["Cache-Control"], "no-store")
            self.assertIn("frame-ancestors 'none'", portal.headers["Content-Security-Policy"])
            self.assertNotIn(self.oauth.owner_subject, portal.text)
            self.assertEqual(self.client.get("/link/client.js").status_code, 200)

    def test_token_is_bound_to_the_resource_owner_and_scope(self):
        cases = (
            ({"aud": "https://other.example.test/mcp"}, 401),
            ({"iss": "https://other.example.test/realm"}, 401),
            ({"sub": "different-user"}, 401),
            ({"scope": "profile"}, 403),
            ({"exp": int(time()) - 1}, 401),
        )
        with self.client:
            for changes, expected in cases:
                with self.subTest(changes=changes):
                    response = self.initialize("Bearer " + self.issue(**changes))
                    self.assertEqual(response.status_code, expected, response.text)

    def test_managed_browser_limits_navigation_to_lidl(self):
        self.assertTrue(allowed_request("https://accounts.lidl.com/Account/Login", "Document"))
        for address in ("http://accounts.lidl.com/", "https://accounts.lidl.com.example.test/",
                        "https://127.0.0.1/", "https://:@accounts.lidl.com/",
                        "https://accounts.lidl.com:8443/", "com.lidlplus.app://callback"):
            with self.subTest(address=address):
                self.assertFalse(allowed_request(address, "Document"))
        self.assertTrue(allowed_request("https://img.lidl/example.png", "Image"))
        self.assertFalse(allowed_request("https://img.lidl/example", "Document"))

    def test_callback_saves_encrypted_session_and_cannot_be_replayed(self):
        start = self.link.start()
        self.assertEqual(urlsplit(start["url"]).path, "/link")
        secret = urlsplit(start["url"]).fragment
        attempt = self.link.attempt
        redirect = f"com.lidlplus.app://callback?code=fixture-code&state={attempt.state}"
        self.assertTrue(self.link.matches_callback(redirect, attempt.state))
        self.assertFalse(self.link.matches_callback(redirect, "wrong-state"))
        browser = AsyncMock(return_value=(redirect, "authorizing"))
        with self.client, patch.object(self.link, "open_browser", browser):
            with patch("lidl_plus_mcp.lidl.client.exchange", return_value={"refresh_token": "fixture-refresh"}) as exchange:
                with self.client.websocket_connect("/link/socket", headers=self.headers) as socket:
                    socket.send_text(secret)
                    self.assertEqual(socket.receive_json(), {"status": "opening"})
                    self.assertEqual(socket.receive_json(), {"status": "linked"})
                with self.client.websocket_connect("/link/socket", headers=self.headers) as socket:
                    socket.send_text(secret)
                    self.assertEqual(socket.receive_json(), {"status": "unavailable"})
                exchange.assert_called_once()
        self.assertEqual(self.link.status(), "linked")
        self.assertEqual(attempt.secret + attempt.verifier + attempt.state + attempt.login_url, "")
        self.assertEqual(self.credentials.read(), "fixture-refresh")
        self.assertNotIn(b"fixture-refresh", self.credentials.token_path.read_bytes())

    def test_invalid_origin_and_lidl_rejection_do_not_write_a_session(self):
        secret = urlsplit(self.link.start()["url"]).fragment
        with self.client, patch.object(self.link, "open_browser",
                                       AsyncMock(return_value=(None, "lidl_rejected"))):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/link/socket", headers={"Origin": "https://other.invalid"}):
                    self.fail("An unrelated origin must not connect.")
            with self.client.websocket_connect("/link/socket", headers=self.headers) as socket:
                socket.send_text("incorrect")
                self.assertEqual(socket.receive_json(), {"status": "unavailable"})
            with self.client.websocket_connect("/link/socket", headers=self.headers) as socket:
                socket.send_text(secret)
                self.assertEqual(socket.receive_json(), {"status": "opening"})
                self.assertEqual(socket.receive_json(), {"status": "lidl_rejected"})
        self.assertFalse(self.credentials.token_path.exists())
