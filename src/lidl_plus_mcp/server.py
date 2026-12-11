"""Expose Lidl queries through local and remote MCP transports."""
import argparse
import asyncio
from datetime import date, datetime
from functools import wraps
from getpass import GetPassWarning, getpass
import os
import re
import sys
import unicodedata
import warnings
import webbrowser

from filelock import Timeout
import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .demo import DemoSource
from .lidl.client import SessionExpired, TransportError, begin_login
from .live import LiveSource, finish_login
from .location import PreferredStore, TemporaryStore
from .offers import MADRID
from .storage import CredentialStore

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)


def safe_errors(function):
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except SessionExpired:
            raise ToolError("A Lidl Plus session is required. Ask for the browser sign-in link if supported, "
                            "or run lidl-plus-mcp login on the MCP host.") from None
        except TransportError as error:
            if error.status == 404:
                raise ToolError("Lidl did not find the requested record.") from None
            if error.status is None:
                raise ToolError("Lidl returned an invalid response or is unavailable.") from None
            raise ToolError("The Lidl service is unavailable.") from None
        except httpx.HTTPError:
            raise ToolError("The Lidl service is unavailable.") from None
        except Timeout:
            raise ToolError("The Lidl Plus session is busy. Try again shortly.") from None
        except (OSError, PermissionError):
            raise ToolError("The local Lidl Plus session is unavailable.") from None
        except (KeyError, ValueError, TypeError, ArithmeticError, LookupError):
            raise ToolError("The requested data is unavailable or Lidl returned an invalid record.") from None
    return call


def input_date(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ToolError("Use dates in YYYY-MM-DD format.")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ToolError("Use a valid calendar date.") from None


def search_key(text):
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def require_store(value, mode):
    pattern = r"ES[0-9]{1,10}" if mode == "live" else r"DEMO[0-9]{2}"
    if not re.fullmatch(pattern, value):
        raise ToolError("Use a store identifier returned by find_stores.")


def create_server(source, preferences=None, *, public_only=False, port=8000, browser_link=None, oauth=None):
    if browser_link is not None and (oauth is None or public_only):
        raise ValueError("Browser linking requires an OAuth-protected account server.")
    if public_only:
        preferences = TemporaryStore()
    if preferences is None:
        preferences = TemporaryStore() if source.mode == "demo" else PreferredStore(source.mode)
    login_instructions = (
        "If the user explicitly accepts or asks to link, call begin_account_link with confirmed=true, "
        "show the returned link, and ask them to sign in on the page. "
        "After they finish, call check_account_link to check the outcome. "
        if browser_link is not None
        else "If the user accepts, give them the login command to run in their own terminal. "
    )
    local_instructions = (
        "Browse Lidl offers and look up authorized Lidl Plus receipts and coupons. "
        "The demo is fictional and keeps preferences only until the server closes. "
        "For offers or coupons, omit store_id unless the user requests a specific store. "
        "If the tool returns postal_code_required, ask the user for their postal code once, call "
        "set_preferred_store with the code they provided, then retry without store_id. "
        "Use the saved store in future requests. Change it only at the user's request. "
        "When a response has account_link_offer_pending=true, call offer_lidl_plus_link. "
        "Only if it returns offer_available, offer optional account linking once and continue with public offers. "
        + login_instructions +
        "Never include any sign-in secrets in your answer. "
        "Never ask for passwords, tokens, or the login redirect in chat."
    )
    public_instructions = (
        "Browse current public Lidl offers. Ask for a postal code if the user has not supplied "
        "a store, call find_stores, then pass the chosen store_id to search_offers. "
        "This endpoint does not save store preferences or link Lidl Plus accounts."
    )
    server = FastMCP("Lidl Plus", instructions=public_instructions if public_only else local_instructions,
                     host="127.0.0.1", port=port, stateless_http=True, json_response=True,
                     auth=oauth.settings if oauth is not None else None, token_verifier=oauth)

    def result(items, provenance, **metadata):
        return {"mode": source.mode, "source": "Fictional examples" if source.mode == "demo" else provenance,
                "items": items, **metadata}

    @server.tool(annotations=READ_ONLY, structured_output=True)
    @safe_errors
    def find_stores(postal_code: str) -> dict[str, object]:
        """Suggest up to five nearby Lidl stores by postal code without saving a preference."""
        if not re.fullmatch(r"[0-9]{5}", postal_code):
            raise ToolError("Use a five-digit postal code.")
        return result(source.stores(postal_code), "Lidl store directory")

    def link_offer_pending():
        return (not public_only and source.mode == "live" and preferences.link_offer_pending()
                and preferences.read() is not None)

    def resolve_store(store_id):
        if store_id is None:
            preferred = preferences.read()
            if preferred is None:
                return None
            store_id = preferred["code"]
        require_store(store_id, source.mode)
        return store_id

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
                 structured_output=True)
    @safe_errors
    def set_preferred_store(postal_code: str) -> dict[str, object]:
        """Save the nearest Lidl at the user's request. If account_link_offer_pending is true, call offer_lidl_plus_link."""
        if not re.fullmatch(r"[0-9]{5}", postal_code):
            raise ToolError("Use a five-digit postal code.")
        store = source.nearest(postal_code)
        if store is None:
            return result([], "Lidl store directory", status="store_not_found")
        require_store(store["code"], source.mode)
        preferences.save(store)
        return result([store], "Lidl store directory", status="preferred_store_saved",
                      account_link_offer_pending=link_offer_pending())

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
                 structured_output=True)
    @safe_errors
    def offer_lidl_plus_link() -> dict[str, object]:
        """Get the one-time optional account-link offer after a preferred store is set."""
        if source.mode != "live":
            return result([], "Local configuration", status="demo")
        if preferences.read() is None:
            return result([], "Local configuration", status="postal_code_required")
        if source.has_saved_session():
            preferences.claim_link_offer()
            return result([], "Local session", status="session_saved")
        if not preferences.claim_link_offer():
            return result([], "Local configuration", status="offer_already_shown")
        if browser_link is not None:
            return result([], "Local configuration", status="offer_available", optional=True, method="browser")
        return result([], "Local configuration", status="offer_available", optional=True,
                      login_command="lidl-plus-mcp login")

    if browser_link is not None:
        @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                                idempotentHint=False), structured_output=True)
        async def begin_account_link(confirmed: bool) -> dict[str, object]:
            """Create a short-lived sign-in link after the user explicitly agrees to link or renew."""
            if not confirmed:
                return {"status": "confirmation_required"}
            return browser_link.start()

        @server.tool(annotations=READ_ONLY, structured_output=True)
        async def check_account_link() -> dict[str, object]:
            """Check if browser sign-in finished. Never returns account credentials."""
            status = browser_link.status()
            if status == "idle":
                try:
                    if await asyncio.to_thread(source.has_saved_session):
                        status = "session_saved"
                except (OSError, Timeout):
                    status = "session_unavailable"
            return {"status": status}

    @server.tool(annotations=READ_ONLY, structured_output=True)
    @safe_errors
    def search_offers(store_id: str | None = None, query: str = "", date: str | None = None) -> dict[str, object]:
        """Find promotions. Omit store_id to use the locally saved preferred store."""
        store_id = resolve_store(store_id)
        if store_id is None:
            return result([], "Lidl promotions", status="postal_code_required")
        day = input_date(date) if date is not None else datetime.now(MADRID).date().isoformat()
        offers, partial = source.offers(store_id)
        needle = search_key(query.strip())
        matches = [{
            "id": row["external_id"], "name": row["name"], "scope": row["scope"],
            "scope_type": row.get("scope_type", "store"), "starts": row["starts"], "ends": row["ends"],
            "price_cents": row.get("pack_cents"), "original_price_cents": row.get("original_cents"),
            "displayed_rate_cents": row.get("displayed_cents"), "rate_unit": row.get("rate_unit"),
            "currency": row["currency"], "conditions": row.get("conditions"),
            "loyalty_required": row.get("loyalty"), "coupon_required": row.get("coupon"),
            "article_ids": list(dict.fromkeys(str(identifier) for values in row.get("references", {}).values()
                                              for identifier in (values if isinstance(values, list) else [values])
                                              if identifier is not None)),
            "source_url": row["url"],
        } for row in offers if row["starts"] and row["ends"] and row["starts"] <= day <= row["ends"]
            and needle in search_key(row["name"])]
        return result(matches, "Lidl promotions", date=day, partial=partial, store_id=store_id,
                      account_link_offer_pending=link_offer_pending())

    @server.tool(annotations=READ_ONLY, structured_output=True)
    @safe_errors
    def list_receipts(start_date: str | None = None, end_date: str | None = None, limit: int = 20) -> dict[str, object]:
        """List receipt summaries newest first. Optional dates are inclusive."""
        start = input_date(start_date) if start_date is not None else "0001-01-01"
        end = input_date(end_date) if end_date is not None else "9999-12-31"
        if start > end or not 1 <= limit <= 100:
            raise ToolError("Use an ordered date range and a limit between 1 and 100.")
        rows = [row for row in source.receipts() if start <= row["date"] <= end]
        rows.sort(key=lambda row: (row["date"], row["id"]), reverse=True)
        return result(rows[:limit], "Lidl Plus receipts", truncated=len(rows) > limit)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    @safe_errors
    def get_receipt(receipt_id: str) -> dict[str, object]:
        """Read a receipt and any associated refunds by its exact identifier."""
        if not receipt_id.strip() or len(receipt_id) > 160:
            raise ToolError("Use a receipt identifier returned by list_receipts.")
        return result([source.receipt(receipt_id)], "Lidl Plus receipts")

    @server.tool(annotations=READ_ONLY, structured_output=True)
    @safe_errors
    def list_coupons(store_id: str | None = None) -> dict[str, object]:
        """Read personal Lidl Plus coupons. Omit store_id to use the saved preferred store."""
        store_id = resolve_store(store_id)
        if store_id is None:
            return result([], "Lidl Plus coupons", status="postal_code_required")
        return result(source.coupons(store_id), "Lidl Plus coupons", store_id=store_id)

    if public_only:
        for tool in (set_preferred_store, offer_lidl_plus_link, list_receipts, get_receipt, list_coupons):
            server.remove_tool(tool.__name__)
    return server


def login():
    url, verifier, state = begin_login()
    if not webbrowser.open(url):
        print(f"Open this Lidl sign-in URL in your browser: {url}", file=sys.stderr)
    print("Sign in with Lidl and copy the authorization redirect from your browser.", file=sys.stderr)
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        redirect = getpass("Paste the redirect (hidden): ").strip()
    finish_login(redirect, verifier, state, CredentialStore())
    print("Lidl Plus session saved.", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="Local MCP for Lidl offers and Lidl Plus account queries.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run the MCP server.")
    serve.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio",
                       help="Use stdio or Streamable HTTP.")
    serve.add_argument("--browser-account-link", action="store_true",
                       help="Enable authenticated remote account tools and browser sign-in.")
    serve.add_argument("--port", type=int, default=8000, help="Loopback port for Streamable HTTP.")
    serve.add_argument("--live", action="store_true", help="Use live Lidl sources instead of fictional data.")
    commands.add_parser("login", help="Link your own Lidl Plus account interactively.")
    args = parser.parse_args()
    if args.command == "serve":
        if not 1 <= args.port <= 65535:
            serve.error("--port must be between 1 and 65535.")
        source = LiveSource() if args.live else DemoSource()
        if args.browser_account_link:
            if not args.live or args.transport != "streamable-http":
                serve.error("--browser-account-link requires --live and --transport streamable-http.")
            try:
                import playwright.async_api
                import uvicorn
                from .browser_link import BrowserLink
                from .mcp_auth import AccountOAuth

                link = BrowserLink(os.getenv("LIDL_MCP_PUBLIC_ORIGIN", ""), source.credentials)
                oauth = AccountOAuth(link.origin, os.getenv("LIDL_MCP_OAUTH_ISSUER", ""),
                                     os.getenv("LIDL_MCP_OAUTH_JWKS_URL", ""),
                                     os.getenv("LIDL_MCP_OAUTH_OWNER_SUBJECT", ""))
            except ImportError:
                serve.error("Install lidl-plus-mcp[browser] and its Chromium browser first.")
            except ValueError as error:
                serve.error(str(error))
            mcp = create_server(source, port=args.port, browser_link=link, oauth=oauth)
            uvicorn.run(link.app(mcp), host="127.0.0.1", port=args.port,
                        access_log=False, ws_max_size=8192)
            return
        create_server(source, public_only=args.transport == "streamable-http", port=args.port).run(
            transport=args.transport
        )
        return
    try:
        login()
    except (SessionExpired, TransportError, ValueError, Timeout, OSError, EOFError, GetPassWarning):
        parser.exit(1, "Could not link Lidl Plus. Start a new sign-in attempt.\n")


if __name__ == "__main__":
    main()
