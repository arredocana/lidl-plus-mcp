# Lidl Plus MCP

Browse Lidl offers and look up your Lidl Plus receipts and coupons with a local, read-only MCP server. This is an unofficial community project.

## Install and try the offline demo

Requires Python 3.11 or newer. From a checkout, create and activate a virtual environment and run:

```sh
python -m pip install .
lidl-plus-mcp serve
```

The server waits for a client over standard input and output. Start it through your agent's MCP settings. For a host that uses an `mcpServers` JSON configuration:

```json
{
  "mcpServers": {
    "lidl-plus": {
      "command": "lidl-plus-mcp",
      "args": ["serve"]
    }
  }
}
```

On minimal Debian or Ubuntu hosts, if creating the environment fails because `ensurepip` is missing, install the `python3-venv` package (or the matching version-specific package, such as `python3.11-venv`). Then recreate the virtual environment and install the project inside it.

```sh
sudo apt install python3-venv
python3 -m venv .venv
.venv/bin/python -m pip install .
```

If your host cannot resolve the command, use the absolute path to the executable in your virtual environment. On Windows it is under `Scripts`; on Linux and macOS it is under `bin`.

Try asking “Show me coffee offers at my nearest Lidl.” The first time, give the agent the demo postal code `28001` when it asks. It can then save the resolved store and use it for offers and coupons. Demo stores, products, prices, receipts and coupons are fictional. Demo tools work without network access. The demo keeps your store choice in memory only. Closing the server clears it. No account login is needed.

In live mode, the preference follows your local OS user across chats and MCP clients on the same machine. To change it, ask the agent to set your preferred store using a new postal code. You can also ask to check a different store for one query.

Live setup ranks stores by straight-line distance from the postal-code center. The server downloads the [GeoNames postal-code dataset](https://download.geonames.org/export/zip/) and looks up the code locally. GeoNames supplies the approximate coordinates. The MCP saves the chosen store in your user data directory.

## Tools

| Tool | Purpose |
| --- | --- |
| `find_stores` | Suggest up to five nearby stores by straight-line distance from a postal code, with no change to the preferred store. |
| `set_preferred_store` | Find the closest store for a postal code and save it locally at the user's request. |
| `offer_lidl_plus_link` | Check and record the one-time optional offer to link a Lidl Plus account. |
| `search_offers` | Search the preferred store or an explicit store by product name and optional date. Accented and unaccented searches match the same product names. Results report validity, price, conditions, geographic scope and source. |
| `list_receipts` | List receipt totals, optionally restricted to an inclusive date range. |
| `get_receipt` | Read a receipt with its purchased items, discounts, taxes and linked refunds. |
| `list_coupons` | Read coupons for the preferred store or an explicit store, including activation status and restrictions. |

Money is represented in integer euro cents. Receipt totals represent amounts paid. Offers provide published prices. A partial offers response means some source data was incomplete. A missing price is null. Date inputs use `YYYY-MM-DD` and the Europe/Madrid calendar.

## Connect to Lidl Plus

Run `serve --live` to browse current offers. A connected MCP server can return public offers without a Lidl Plus account. After you explicitly save a preferred store, the agent can offer to link Lidl Plus once. Finding nearby stores or querying an explicit store does not trigger first-time setup. If you skip it, you can keep browsing offers and link the account later. To link, run `lidl-plus-mcp login` in a terminal on the MCP host, using the same OS user as the MCP process. On a headless server, open the sign-in link on your own computer and paste the redirect into the host terminal, never the chat. Restrict access to trusted agents and roles before linking a personal account. The saved session is reused across chats and local MCP clients running under the same OS user. Sign in on the Lidl page. To retrieve the final `com.lidlplus.app://callback` URL if your browser does not display it, enable **Preserve log** in the browser's Network panel before submitting the login and inspect the final redirect's **Location** response header. Paste the complete redirect into the hidden terminal prompt. The redirect contains a short-lived sign-in code. Keep it private. After signing in, use `["serve", "--live"]` as the arguments in your MCP configuration.

The refresh token is encrypted in the current user's application data directory. Keep that directory private. It contains the encryption key as well as the encrypted token. The code only exposes query tools. Use the Lidl Plus app to activate coupons. Lidl's unofficial endpoints can change. The live adapter currently targets a single market. Automated tests use simulated responses. Verification with a live account is pending.

Tool results are visible to the MCP host and may be sent to its model provider. Use the demo to try a hosted agent without giving it any account data.

## Agent compatibility

The demo is tested with the official Python MCP client over stdio. Any host that runs a local command on the same machine can use that transport. Grok Bot's hosted stdio processes run on the bot's cloud computer, so they cannot launch this installation on your PC. Dot and Muse have not been verified. The default stdio server opens no network listener. [Grok Bot MCP transports](https://docs.grok.com/grok-bot/mcp)

## Public offers for web agents

To run the public tools on a server that can be reached by agents over HTTPS:

```sh
lidl-plus-mcp serve --live --transport streamable-http --port 8000
```

The service binds to localhost. On a VPS, publish only `/mcp` through your HTTPS reverse proxy and pass the loopback upstream host header. Add the resulting URL as a custom Streamable HTTP MCP server in each supported client. Only `find_stores` and `search_offers` are available over HTTP. Pass a store ID from the directory when searching. The endpoint does not use or save account sessions or preferences.

## Browser account linking on a VPS

The optional browser mode serves a **single Lidl Plus account** to trusted agents using standard MCP over HTTPS. On the VPS, in a virtual environment:

```sh
python -m pip install '.[browser]'
python -m playwright install --with-deps chromium
```

Run the service as a dedicated, unprivileged user on a host that supports Chromium's sandbox. Supply the HTTPS origin and a random, private bearer token through the service environment. Generate a token with `python -c 'import secrets; print(secrets.token_urlsafe(32))'` and keep it in your service's secret store.

```sh
LIDL_MCP_PUBLIC_ORIGIN=https://lidl-mcp.example.org \
LIDL_MCP_ACCESS_TOKEN='replace-with-your-service-token' \
lidl-plus-mcp serve --live --transport streamable-http --browser-account-link --port 8000
```

Configure the reverse proxy for that origin to forward `/mcp`, `/link` and `/link/*` to `127.0.0.1:8000`. Use TLS, preserve the `Authorization` header for MCP and the `Origin` header for browser requests, and allow WebSocket upgrades on `/link/socket`. Set the upstream Host header to the loopback address and port. Keep the port private and use one service process per account. Do not log request bodies, authorization headers or WebSocket messages.

Add `https://lidl-mcp.example.org/mcp` to a client that supports Streamable HTTP and an `Authorization: Bearer <your-service-token>` header. Store the token in the client's connector settings. Every client with the token can access the same account data after linking. Use a separate deployment and token for each account.

Ask the agent to find and save your preferred store. It can offer account linking once, then return a short-lived link after you accept. Open it in your browser and choose **Open Lidl sign-in**. Complete the Lidl login in the isolated browser displayed by the server, close the page after confirmation, and return to the agent. Enter credentials only in the Lidl page shown there. The relay sends browser input to your VPS, so use a server you trust. The browser closes after the attempt and the connector stores the refresh token encrypted under the service user. The link does not require an extension, terminal, or a pasted redirect.

Automated tests cover the callback with simulated authorization. Lidl may reject sign-in from a VPS or managed browser, in which case the attempt stops and the agent can still search public offers. A real account sign-in on your VPS remains to be verified.

## Development

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
```

Tests use fictional records and mocked Lidl endpoints. See [Third-party notices](THIRD_PARTY_NOTICES.txt) for receipt parser attribution.
