"""Lidl ES transport. Callers supply refresh-token storage and serialize renewal."""
import base64
import hashlib
import json
import os
import secrets
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

ACCOUNTS = "https://accounts.lidl.com/connect/"
TICKETS = "https://tickets.lidlplus.com/api"
CLIENT_ID = "LidlPlusNativeClient"
REDIRECT = "com.lidlplus.app://callback"


class SessionExpired(Exception):
    pass


class TransportError(Exception):
    def __init__(self, status=None):
        self.status = status
        super().__init__("Lidl request failed")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, url):
        return None


def tls_context():
    if os.name == "nt":
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    return ssl.create_default_context()


def request_json(request):
    # Rotate the refresh token only once. A lost response is ambiguous and
    # replaying the POST can invalidate the session.
    attempts = 3 if request.get_method() == "GET" else 1
    opener = build_opener(HTTPSHandler(context=tls_context()), NoRedirect())
    for attempt in range(attempts):
        wait = 2**attempt
        try:
            with opener.open(request, timeout=15) as response:
                data = json.load(response)
                if not isinstance(data, dict):
                    raise TransportError()
                return data
        except HTTPError as error:
            if error.code == 401 or (error.code == 400 and request.full_url == ACCOUNTS + "token"):
                raise SessionExpired("Lidl rejected the session") from None
            if attempt == attempts-1 or (error.code != 429 and error.code < 500):
                raise TransportError(error.code) from None
            retry_after = error.headers.get("Retry-After", "")
            if retry_after.isascii() and retry_after.isdigit():
                if len(retry_after) > 3 or int(retry_after) > 30:
                    raise TransportError(error.code) from None
                wait = max(wait, int(retry_after))
        except (URLError, TimeoutError):
            if attempt == attempts-1:
                raise TransportError() from None
        except (ValueError, UnicodeError):
            raise TransportError() from None
        time.sleep(wait)


def begin_login():
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = dict(client_id=CLIENT_ID, response_type="code", scope="openid profile offline_access lpprofile lpapis",
                  redirect_uri=REDIRECT, code_challenge=challenge, code_challenge_method="S256",
                  Country="ES", language="es-ES", state=state)
    return ACCOUNTS+"authorize?"+urlencode(params), verifier, state


def exchange(params):
    public_client_auth = base64.b64encode((CLIENT_ID+":secret").encode()).decode()
    return request_json(Request(ACCOUNTS+"token", data=urlencode(params).encode(),
                                headers={"Authorization":"Basic "+public_client_auth}))


def complete_login(code, verifier, expected_state, returned_state):
    if not expected_state or not secrets.compare_digest(expected_state, returned_state):
        raise ValueError("Invalid authorization state")
    return redeem_code(code, verifier)


def redeem_code(code, verifier):
    return exchange(dict(grant_type="authorization_code", code=code, code_verifier=verifier, redirect_uri=REDIRECT))


class LidlClient:
    def __init__(self, load_refresh, save_refresh, app_version="16.45.5"):
        self.load_refresh = load_refresh
        self.save_refresh = save_refresh
        self.app_version = app_version
        self.access = None
        self.expires = 0

    def get(self, path):
        if time.monotonic() >= self.expires or not self.access:
            refresh = self.load_refresh()
            if not refresh:
                raise SessionExpired("Sign in to Lidl Plus again")
            credentials = exchange(dict(grant_type="refresh_token", refresh_token=refresh))
            if credentials.get("refresh_token"):
                self.save_refresh(credentials["refresh_token"])
            self.access = credentials["access_token"]
            self.expires = time.monotonic()+int(credentials.get("expires_in",3600))-60
        return request_json(Request(TICKETS+path, headers={"Authorization":"Bearer "+self.access,
            "App-Version":self.app_version,"Operating-System":"iOs","App":"com.lidl.eci.lidl.plus","Accept-Language":"es"}))

    def list_tickets(self):
        page, seen = 1, set()
        while True:
            data = self.get(f"/v2/ES/tickets?pageNumber={page}&onlyFavorite=false")
            entries = data.get("tickets")
            if not isinstance(entries, list) or any(not isinstance(row, dict) or not row.get("id") for row in entries):
                raise TransportError()
            if not entries:
                return
            new = [r for r in entries if r["id"] not in seen]
            if not new:
                raise TransportError()
            for row in new:
                if row["id"] not in seen:
                    seen.add(row["id"])
                    yield row
            if data.get("totalCount") is not None and len(seen)>=int(data["totalCount"]):
                return
            page += 1

    def ticket(self, external_id):
        return self.get("/v3/ES/tickets/"+quote(external_id,safe=""))
