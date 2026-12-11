from base64 import urlsafe_b64encode
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientMetadata

from lidl_plus_mcp.browser_link import BrowserLink
from lidl_plus_mcp.location import PreferredStore
from lidl_plus_mcp.mcp_auth import ACCOUNT_SCOPE, AccountOAuth
from lidl_plus_mcp.server import create_server
from lidl_plus_mcp.storage import CredentialStore


class ClientStorage:
    client = None
    tokens = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client):
        self.client = client


class TestIssuer:
    def __init__(self, account):
        self.account = account
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.clients = {}
        self.codes = {}

    def respond(self, request):
        path = request.url.path
        if "/.well-known/" in path:
            return httpx.Response(200, json={
                "issuer": self.account.issuer,
                "authorization_endpoint": self.account.issuer + "/authorize",
                "token_endpoint": self.account.issuer + "/token",
                "registration_endpoint": self.account.issuer + "/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
                "scopes_supported": [ACCOUNT_SCOPE],
            })
        if path.endswith("/keys"):
            key = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            return httpx.Response(200, json={"keys": [{**key, "kid": "test-key", "alg": "RS256"}]})
        if path.endswith("/register"):
            metadata = json.loads(request.content)
            client_id = f"test-client-{len(self.clients) + 1}"
            self.clients[client_id] = metadata
            return httpx.Response(201, json={**metadata, "client_id": client_id})
        if path.endswith("/authorize"):
            query = dict(request.url.params)
            assert query["resource"] == self.account.resource
            assert query["code_challenge_method"] == "S256"
            assert query["redirect_uri"] in self.clients[query["client_id"]]["redirect_uris"]
            code = f"fixture-code-{len(self.codes) + 1}-{query['client_id']}"
            self.codes[code] = query
            return httpx.Response(302, headers={"Location": query["redirect_uri"] + "?" + urlencode({
                "code": code, "state": query["state"], "iss": self.account.issuer,
            })})
        if path.endswith("/token"):
            fields = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
            authorization = self.codes.pop(fields["code"])
            assert fields["client_id"] == authorization["client_id"]
            assert fields["redirect_uri"] == authorization["redirect_uri"]
            assert fields["resource"] == self.account.resource
            assert urlsafe_b64encode(sha256(fields["code_verifier"].encode()).digest()).decode().rstrip("=") == (
                authorization["code_challenge"]
            )
            now = int(time())
            token = jwt.encode({
                "iss": self.account.issuer, "aud": self.account.resource, "sub": self.account.owner_subject,
                "exp": now + 300, "iat": now, "scope": ACCOUNT_SCOPE, "client_id": fields["client_id"],
            }, self.key, algorithm="RS256", headers={"kid": "test-key", "typ": "at+jwt"})
            return httpx.Response(200, json={"access_token": token, "token_type": "Bearer", "expires_in": 300})
        return httpx.Response(404)


class AccountSource:
    mode = "live"

    def __init__(self, credentials):
        self.credentials = credentials

    def has_saved_session(self):
        return bool(self.credentials.read())

    def receipts(self):
        assert self.has_saved_session()
        yield {"id": "test-receipt", "date": "2026-01-15", "paid_cents": 399}

    def coupons(self, store_id):
        assert self.has_saved_session() and store_id == "ES1000"
        return [{"id": "test-coupon", "title": "Fictional benefit"}]


class OAuthMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_oauth_clients_reuse_one_browser_linked_account(self):
        with TemporaryDirectory() as directory:
            directory = Path(directory)
            credentials = CredentialStore(directory)
            preferences = PreferredStore("live", directory)
            preferences.save({"code": "ES1000", "label": "Fixture store", "address": "Fixture address"})
            link = BrowserLink("https://mcp.example.test", credentials)
            auth = AccountOAuth(link.origin, "https://issuer.example.test/realm",
                                "https://issuer.example.test/realm/keys", "fixture-owner")
            issuer = TestIssuer(auth)
            server = create_server(AccountSource(credentials), preferences, browser_link=link, oauth=auth)
            app = link.app(server)
            asgi = httpx.ASGITransport(app=app)
            client_type = httpx.AsyncClient

            async def dispatch(request):
                if request.url.host == "issuer.example.test":
                    return issuer.respond(request)
                self.assertEqual(request.url.host, "mcp.example.test")
                # Simulate the documented TLS reverse proxy's loopback Host header.
                request.headers["Host"] = "127.0.0.1:8000"
                return await asgi.handle_async_request(request)

            async def connect_and_query(name, *, link_account=False):
                storage = ClientStorage()
                callback = {}

                async def authorize(url):
                    response = issuer.respond(httpx.Request("GET", url))
                    query = parse_qs(urlsplit(response.headers["Location"]).query)
                    callback.update({key: value[0] for key, value in query.items()})

                async def receive():
                    return callback["code"], callback["state"]

                oauth = OAuthClientProvider(
                    auth.resource, OAuthClientMetadata(client_name=name, redirect_uris=["http://127.0.0.1:7777/callback"],
                                                       scope=ACCOUNT_SCOPE, token_endpoint_auth_method="none"),
                    storage, authorize, receive,
                )
                async with client_type(transport=httpx.MockTransport(dispatch), auth=oauth) as client:
                    async with streamable_http_client(auth.resource, http_client=client) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            if link_account:
                                offer = await session.call_tool("offer_lidl_plus_link", {})
                                self.assertEqual(offer.structuredContent["method"], "browser")
                                start = await session.call_tool("begin_account_link", {"confirmed": True})
                                secret = urlsplit(start.structuredContent["url"]).fragment
                                attempt = link.claim(secret)
                                redirect = ("com.lidlplus.app://callback?code=fixture-code&state=" + attempt.state)
                                with patch("lidl_plus_mcp.lidl.client.exchange",
                                           return_value={"refresh_token": "fixture-lidl-session"}):
                                    attempt.status = await link.finish(redirect, attempt)
                                self.assertEqual(attempt.status, "linked")
                            for tool, identifier in (("list_receipts", "test-receipt"), ("list_coupons", "test-coupon")):
                                response = await session.call_tool(tool, {})
                                self.assertFalse(response.isError, response)
                                self.assertEqual(response.structuredContent["items"][0]["id"], identifier)
                return storage.client.client_id

            async with app.router.lifespan_context(app):
                with patch("lidl_plus_mcp.mcp_auth.httpx.AsyncClient",
                           side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(dispatch), **kwargs)):
                    first = await connect_and_query("Fixture MCP client A", link_account=True)
                    second = await connect_and_query("Fixture MCP client B")
            self.assertNotEqual(first, second)
            self.assertEqual(len(issuer.clients), 2)
