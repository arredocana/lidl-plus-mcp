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

If your host cannot resolve the command, use the absolute path to the executable in your virtual environment. On Windows it is under `Scripts`; on Linux and macOS it is under `bin`.

Try asking “Show me coffee offers at my nearest Lidl.” The first time, give the agent the demo postal code `28001` when it asks. It can then save the resolved store and use it for offers and coupons. Demo stores, products, prices, receipts and coupons are fictional. Demo tools work without network access. The demo keeps your store choice in memory only. Closing the server clears it. No account login is needed.

In live mode, the preference follows your local OS user across chats and MCP clients on the same machine. To change it, ask the agent to set your preferred store using a new postal code. You can also ask to check a different store for one query.

Live setup ranks stores by straight-line distance from the postal-code center. The server downloads the [GeoNames postal-code dataset](https://download.geonames.org/export/zip/) and looks up the code locally. GeoNames supplies the approximate coordinates. The MCP saves the chosen store in your user data directory.

## Tools

| Tool | Purpose |
| --- | --- |
| `find_stores` | Find stores by five-digit postal code and return their IDs. |
| `set_preferred_store` | Find the closest store for a postal code and save it locally at the user's request. |
| `offer_lidl_plus_link` | Check and record the one-time optional offer to link a Lidl Plus account. |
| `search_offers` | Search the preferred store or an explicit store by product name and optional date. Results report validity, price, conditions, geographic scope and source. |
| `list_receipts` | List receipt totals, optionally restricted to an inclusive date range. |
| `get_receipt` | Read a receipt with its purchased items, discounts, taxes and linked refunds. |
| `list_coupons` | Read coupons for the preferred store or an explicit store, including activation status and restrictions. |

Money is represented in integer euro cents. Receipt totals represent amounts paid. Offers provide published prices. A partial offers response means some source data was incomplete. A missing price is null. Date inputs use `YYYY-MM-DD` and the Europe/Madrid calendar.

## Connect to Lidl Plus

Run `serve --live` to browse current offers. After you save a preferred store, the agent can offer to link Lidl Plus once. If you skip it, you can keep browsing offers and link the account later. To link, run `lidl-plus-mcp login` in your own terminal. The saved session is reused across chats and local MCP clients running under the same OS user. Sign in on the Lidl page. To retrieve the final `com.lidlplus.app://callback` URL if your browser does not display it, enable **Preserve log** in the browser's Network panel before submitting the login and inspect the final redirect's **Location** response header. Paste the complete redirect into the hidden terminal prompt. The redirect contains a short-lived sign-in code. Keep it private. After signing in, use `["serve", "--live"]` as the arguments in your MCP configuration.

The refresh token is encrypted in the current user's application data directory. Keep that directory private. It contains the encryption key as well as the encrypted token. The code only exposes query tools. Use the Lidl Plus app to activate coupons. Lidl's unofficial endpoints can change. The live adapter currently targets a single market. Automated tests use simulated responses. Verification with a live account is pending.

Tool results are visible to the MCP host and may be sent to its model provider. Use the demo to try a hosted agent without giving it any account data.

## Agent compatibility

The demo is tested with the official Python MCP client over stdio. Any host that runs a local command on the same machine can use that transport. Grok Bot's hosted stdio processes run on the bot's cloud computer, so they cannot launch this installation on your PC. Dot and Muse have not been verified. This server uses stdio and opens no network listener. [Grok Bot MCP transports](https://docs.grok.com/grok-bot/mcp)

## Development

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
```

Tests use fictional records and mocked Lidl endpoints. See [Third-party notices](THIRD_PARTY_NOTICES.txt) for receipt parser attribution.
