"""Single-user browser authorization for the authenticated remote MCP."""
import asyncio
from base64 import b64encode
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from importlib.resources import files
import json
import os
from secrets import compare_digest, token_urlsafe
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from .lidl.client import REDIRECT, SessionExpired, TransportError, begin_login
from .live import finish_login

LOGIN_HOST = "accounts.lidl.com"
WIDTH, HEIGHT = 900, 750
LINK_SECONDS = 300
VIEWER_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
KEYS = {"Backspace", "Delete", "Enter", "Tab", "Shift+Tab", "Escape", "Home", "End",
        "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "ControlOrMeta+A"}


@dataclass
class Attempt:
    secret: str
    login_url: str
    verifier: str
    state: str
    expires: float
    status: str = "waiting"


class BrowserLink:
    def __init__(self, base_url, access_token, credentials):
        url = urlsplit(base_url)
        if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None or
                url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("LIDL_MCP_PUBLIC_ORIGIN must be an HTTPS origin without a path.")
        if len(access_token) < 32 or not access_token.isascii() or not all(
            char.isalnum() or char in "-_" for char in access_token
        ):
            raise ValueError("LIDL_MCP_ACCESS_TOKEN must be a random URL-safe token of at least 32 characters.")
        self.origin = f"https://{url.netloc}"
        self.bearer = ("Bearer " + access_token).encode()
        self.credentials = credentials
        self.attempt = None

    def start(self):
        if self.attempt and self.attempt.status == "running":
            return {"status": "in_progress"}
        if self.status() == "waiting":
            return self.offer(self.attempt)
        login_url, verifier, state = begin_login()
        self.attempt = Attempt(token_urlsafe(32), login_url, verifier, state, monotonic() + LINK_SECONDS)
        return self.offer(self.attempt)

    def offer(self, attempt):
        return {"status": "waiting", "url": f"{self.origin}/link#{attempt.secret}",
                "expires_in_seconds": max(0, int(attempt.expires - monotonic()))}

    def status(self):
        attempt = self.attempt
        if not attempt:
            return "idle"
        if attempt.status == "waiting" and monotonic() >= attempt.expires:
            self.attempt = None
            return "expired"
        return attempt.status

    def claim(self, secret):
        if self.status() != "waiting":
            return None
        attempt = self.attempt
        if not isinstance(secret, str) or not compare_digest(secret.encode(), attempt.secret.encode()):
            return None
        attempt.status = "running"
        attempt.secret = ""
        return attempt

    def matches_callback(self, target, state):
        parsed, expected = urlsplit(target), urlsplit(REDIRECT)
        return ((parsed.scheme, parsed.netloc, parsed.path) == (expected.scheme, expected.netloc, expected.path)
                and parse_qs(parsed.query).get("state") == [state])

    async def finish(self, redirect, attempt):
        try:
            await asyncio.to_thread(finish_login, redirect, attempt.verifier, attempt.state, self.credentials)
        except (SessionExpired, TransportError, ValueError, OSError):
            return "authorization_failed"
        return "linked"

    async def viewer(self, _request: Request):
        html = files("lidl_plus_mcp").joinpath("web", "link.html").read_bytes()
        ws_origin = self.origin.replace("https://", "wss://", 1)
        return Response(html, media_type="text/html", headers={
            **VIEWER_HEADERS,
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                f"connect-src {ws_origin}; img-src blob:; frame-ancestors 'none'; base-uri 'none'"
            ),
        })

    async def script(self, _request: Request):
        javascript = files("lidl_plus_mcp").joinpath("web", "link.js").read_bytes()
        return Response(javascript, media_type="text/javascript", headers=VIEWER_HEADERS)

    async def connect(self, socket):
        if socket.headers.get("origin") != self.origin:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            secret = await asyncio.wait_for(socket.receive_text(), 8)
        except WebSocketDisconnect:
            return
        except (TimeoutError, KeyError):
            await socket.close(code=1008)
            return
        attempt = self.claim(secret)
        if attempt is None:
            await socket.send_json({"status": "unavailable"})
            await socket.close()
            return
        outcome = "browser_error"
        try:
            await socket.send_json({"status": "opening"})
            async with asyncio.timeout(max(0, attempt.expires - monotonic())):
                redirect, outcome = await self.open_browser(socket, attempt)
            if redirect:
                outcome = await self.finish(redirect, attempt)
        except TimeoutError:
            outcome = "expired"
        except WebSocketDisconnect:
            outcome = "cancelled"
        finally:
            attempt.verifier = attempt.state = attempt.login_url = ""
            attempt.status = outcome
            with suppress(WebSocketDisconnect, RuntimeError, OSError):
                await socket.send_json({"status": outcome})
                await socket.close()

    async def open_browser(self, socket, attempt):
        from playwright.async_api import Error as BrowserError, async_playwright

        try:
            async with async_playwright() as playwright:
                environment = {key: value for key, value in os.environ.items() if not key.startswith("LIDL_MCP_")}
                browser = await playwright.chromium.launch(
                    headless=True, chromium_sandbox=True, env=environment,
                )
                try:
                    context = await browser.new_context(
                        viewport={"width": WIDTH, "height": HEIGHT}, accept_downloads=False, service_workers="block",
                    )
                    page = await context.new_page()
                    context.on("page", lambda popup: asyncio.create_task(popup.close()))
                    callback = asyncio.get_running_loop().create_future()
                    await self.watch_redirect(context, page, attempt, callback)
                    await page.goto(attempt.login_url, wait_until="commit", timeout=25000)
                    await socket.send_json({"status": "sign_in"})
                    return await interact(socket, page, callback)
                finally:
                    await browser.close()
        except BrowserError:
            return None, "browser_error"

    async def watch_redirect(self, context, page, attempt, callback):
        from playwright.async_api import Error as BrowserError

        session = await context.new_cdp_session(page)

        async def watch(event):
            request_id = event["requestId"]
            response_status = event.get("responseStatusCode")
            try:
                if response_status is None and not allowed_request(event["request"]["url"], event["resourceType"]):
                    await session.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"})
                    return
            except (BrowserError, ValueError):
                if not callback.done():
                    callback.set_result((None, "browser_error"))
                return
            location = next((header["value"] for header in event.get("responseHeaders", [])
                             if header["name"].lower() == "location"), "")
            try:
                if location.startswith(REDIRECT) and self.matches_callback(location, attempt.state):
                    await session.send("Fetch.fulfillRequest", {
                        "requestId": request_id,
                        "responseCode": 200,
                        "responseHeaders": [{"name": "Content-Type", "value": "text/plain"}],
                        "body": b64encode(b"Finishing the Lidl Plus connection.").decode(),
                    })
                    if not callback.done():
                        callback.set_result((location, "authorizing"))
                else:
                    await session.send("Fetch.continueRequest", {"requestId": request_id})
                    if response_status in (403, 429) and not callback.done():
                        callback.set_result((None, "lidl_rejected"))
            except (BrowserError, ValueError):
                if not callback.done():
                    callback.set_result((None, "browser_error"))

        login = urlsplit(attempt.login_url)
        session.on("Fetch.requestPaused", watch)
        await session.send("Fetch.enable", {"patterns": [
            {"urlPattern": "*", "requestStage": "Request"},
            {"urlPattern": f"{login.scheme}://{login.netloc}/*", "resourceType": "Document", "requestStage": "Response"},
        ]})

    def app(self, mcp):
        inner = mcp.streamable_http_app()

        @asynccontextmanager
        async def lifespan(_app):
            async with inner.router.lifespan_context(inner):
                yield

        async def authorized(scope, receive, send):
            if scope["type"] != "http":
                await send({"type": "websocket.close", "code": 1008})
                return
            matches = [value for name, value in scope["headers"] if name == b"authorization"]
            if len(matches) != 1 or not compare_digest(matches[0], self.bearer):
                response = Response(status_code=401, headers={"WWW-Authenticate": "Bearer", **VIEWER_HEADERS})
                await response(scope, receive, send)
                return
            await inner(scope, receive, send)

        return Starlette(lifespan=lifespan, routes=[
            Route("/link", self.viewer),
            Route("/link/client.js", self.script),
            WebSocketRoute("/link/socket", self.connect),
            Mount("/", app=authorized),
        ])


def allowed_request(url, resource_type):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443)):
        return False
    if resource_type == "Document":
        return host == LOGIN_HOST
    return host == LOGIN_HOST or host.endswith((".lidl.com", ".lidlplus.com", ".lidl"))


async def interact(socket, page, callback):
    async def frames():
        previous = None
        while True:
            frame = await page.screenshot(type="jpeg", quality=60, timeout=8000)
            if frame != previous:
                await socket.send_bytes(frame)
                previous = frame
            await asyncio.sleep(0.35)

    async def input_events():
        while True:
            try:
                event = json.loads(await socket.receive_text())
            except (ValueError, KeyError):
                continue
            if not isinstance(event, dict):
                continue
            kind, value = event.get("type"), event.get("value")
            if kind == "text" and isinstance(value, str) and 0 < len(value) <= 512:
                await page.keyboard.insert_text(value)
            elif kind == "key" and isinstance(value, str) and value in KEYS:
                await page.keyboard.press(value)
            elif kind == "click":
                x, y = event.get("x"), event.get("y")
                if type(x) is int and type(y) is int and 0 <= x < WIDTH and 0 <= y < HEIGHT:
                    await page.mouse.click(x, y)
            elif kind == "scroll" and type(value) is int and abs(value) <= 800:
                await page.mouse.wheel(0, value)

    tasks = (asyncio.create_task(frames()), asyncio.create_task(input_events()))
    try:
        done, _ = await asyncio.wait((*tasks, callback), return_when=asyncio.FIRST_COMPLETED)
        if callback in done:
            return callback.result()
        for task in done:
            task.result()
        return None, "cancelled"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
