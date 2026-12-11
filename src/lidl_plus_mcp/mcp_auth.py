"""Verify OAuth access tokens issued to this MCP and its configured account owner."""
import asyncio
from time import monotonic
from urllib.parse import urlsplit

import httpx
import jwt
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings

ACCOUNT_SCOPE = "lidl:account"


def https_url(value, name):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment):
        raise ValueError(f"{name} must be an HTTPS URL without user info, query or fragment.")
    return value


class AccountOAuth:
    """Single-account OAuth authorization. The configured issuer owns login and consent."""

    def __init__(self, origin, issuer, jwks_url, owner_subject):
        self.resource = https_url(origin + "/mcp", "MCP resource")
        self.issuer = https_url(issuer, "LIDL_MCP_OAUTH_ISSUER")
        self.jwks_url = https_url(jwks_url, "LIDL_MCP_OAUTH_JWKS_URL")
        if not owner_subject.strip():
            raise ValueError("LIDL_MCP_OAUTH_OWNER_SUBJECT must identify the account owner.")
        self.owner_subject = owner_subject
        self.keys = {}
        self.updated = None
        self.last_attempt = None
        self.lock = asyncio.Lock()

    @property
    def settings(self):
        return AuthSettings(issuer_url=self.issuer, resource_server_url=self.resource,
                            required_scopes=[ACCOUNT_SCOPE], validate_token_resource=True)

    async def key_for(self, kid):
        async with self.lock:
            now = monotonic()
            age = now - self.updated if self.updated is not None else float("inf")
            can_refresh = self.last_attempt is None or now - self.last_attempt >= 30
            if (age >= 300 or kid not in self.keys) and can_refresh:
                self.last_attempt = now
                # Fetch keys only from the administrator's configured URL.
                async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
                    response = (await client.get(self.jwks_url)).raise_for_status()
                keys = response.json()["keys"]
                self.keys = {key["kid"]: key for key in keys if isinstance(key, dict)
                             and isinstance(key.get("kid"), str) and key.get("kty") == "RSA"
                             and key.get("alg", "RS256") == "RS256" and key.get("use", "sig") == "sig"}
                self.updated = monotonic()
                age = 0
            return self.keys.get(kid) if age < 300 else None

    async def verify_token(self, token: str) -> AccessToken | None:
        if len(token) > 16384:
            return None
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                return None
            key = await self.key_for(kid)
            if key is None:
                return None
            claims = jwt.decode(token, jwt.PyJWK.from_dict(key, algorithm="RS256").key,
                                algorithms=["RS256"], issuer=self.issuer, audience=self.resource,
                                options={"require": ["iss", "aud", "sub", "exp", "iat"]})
            # Accept RFC 9068 access tokens and Keycloak's bearer access-token format.
            if header.get("typ", "").lower() not in ("at+jwt", "application/at+jwt") and claims.get("typ") != "Bearer":
                return None
            if claims["aud"] not in (self.resource, [self.resource]) or claims["sub"] != self.owner_subject:
                return None
            client_id = claims.get("client_id") or claims.get("azp")
            if not isinstance(client_id, str) or not client_id or not isinstance(claims.get("scope", ""), str):
                return None
            return AccessToken(token=token, client_id=client_id, subject=claims["sub"],
                               scopes=claims.get("scope", "").split(), expires_at=int(claims["exp"]),
                               resource=self.resource)
        except (jwt.PyJWTError, httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
            return None
