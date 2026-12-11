# Self-host account linking

This deployment runs one Lidl Plus account on a Linux VPS. The same setup works for a hosted instance. Put the MCP behind an existing HTTPS reverse proxy and use an OAuth authorization server that your MCP clients can discover.

## Configure the authorization server

1. Use a dedicated realm or policy for this service. Enable browser sign-in, user consent, Authorization Code with PKCE S256, refresh tokens, and OAuth metadata discovery. Use CIMD or Dynamic Client Registration (DCR) for clients that start from a URL. Register specific clients in advance if your issuer or client requires it. Restrict registration and exact redirect URLs to trusted clients.
2. Advertise the `lidl:account` scope and issue signed RS256 **access tokens** for it. Configure the RFC 8707 resource `https://lidl-mcp.example.org/mcp` so it is the token's sole audience. Use the actual MCP URL, including `/mcp`, in your configuration.
3. Identify the owner of the Lidl account by their stable OAuth `sub` claim. Configure the same subject across clients, rather than a pairwise subject per client. Record the issuer URL, its JWKS URL, and the subject in [the environment template](mcp.env.example). The MCP checks the signature, issuer, expiration, audience, owner, and scope. It accepts RFC 9068 access tokens and Keycloak bearer access tokens. Use short access-token lifetimes so withdrawn grants stop working promptly.
4. For Keycloak, follow the [MCP configuration guide](https://www.keycloak.org/securing-apps/mcp-authz-server) for RFC 8707, CIMD and DCR. Enable `resource-indicators`; for CIMD also enable `cimd`, configure the client profile with your MCP resource allow list, and trust only the actual client metadata domains. OpenBot documents its [client metadata and callback behavior](https://github.com/nightly-labs/openbot/blob/main/docs/architecture/integrations.md#add-an-application). Enable the `lidl:account` client scope for your trusted clients and require consent. Keycloak labels its CIMD and resource-indicator features experimental. Another compatible issuer can be used without changes to the MCP.

## Start the VPS service

From the repository root, copy `deploy/mcp.env.example` to `deploy/.env` and fill in the four values. Leave that file out of Git. The Chromium build is pinned and included in the Docker image. Download and verify the corresponding upstream sandbox profile:

```sh
cd deploy
curl -fsSLo seccomp_profile.json https://raw.githubusercontent.com/microsoft/playwright/ae935a43d9e376e4759548f6b3c6905c7b282333/utils/docker/seccomp_profile.json
printf '%s\n' 'cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849  seccomp_profile.json' | sha256sum -c -
docker compose config --quiet && docker compose up -d --build
```

The service uses an unprivileged user with Chromium's sandbox enabled. The VPS must permit unprivileged user namespaces for that sandbox. The container uses Linux host networking and listens only on `127.0.0.1:8000`. Keep that port private. The named volume preserves the encrypted Lidl session and saved store across restarts. Use one deployment and one owner subject per Lidl account.

Reuse the VPS HTTPS virtual host for the configured MCP origin. The [Nginx example](nginx.locations.conf) forwards `/mcp`, its OAuth discovery path and the browser UI with WebSocket support for `/link/socket`. With another proxy, apply the same routes, forward authorization and origin headers, preserve the WebSocket upgrade, and set the upstream Host to `127.0.0.1:8000`. Do not log request bodies, authorization headers, WebSocket frames, or browser input.

If upgrading an existing browser-mode deployment, remove the old static authorization header and reconnect each agent using its OAuth flow. An existing Lidl session can be reused when the account data directory is preserved.

## Acceptance checks

1. Request `https://lidl-mcp.example.org/mcp` without authorization. Expect a `401` Bearer challenge with a `resource_metadata` URL. Fetch it and check the issuer, resource URL, and `lidl:account` scope.
2. Add that same `/mcp` URL in OpenBot and a second independent MCP client such as Claude. Use the client's OAuth connection flow in both, authorizing as the configured owner.
3. In the first client, save a preferred store if needed and accept the invitation to link Lidl Plus. If the invitation has already appeared, ask to link explicitly. Open the link, finish the sign-in in the displayed Lidl page, and wait for confirmation. The browser runs on the VPS.
4. In both clients, list receipts and coupons. Record success and counts. Check that a connection with a different OAuth subject cannot use the tools. Keep real receipt data and secrets out of test reports.

Lidl can reject a managed browser or VPS sign-in. If it does, the link reports the failure and the MCP does not save a new Lidl session. Browser linking does not activate coupons, make purchases, or make offers contingent on linking.
