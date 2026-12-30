---
sidebar_position: 4
title: SSO Proxy Auth
description: Route Houndarr behind Authentik, Authelia, oauth2-proxy, or Nginx forward-auth so the SSO session handles login.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';

# SSO Proxy Auth

If you use an identity provider like Authentik, Authelia, or
oauth2-proxy, Houndarr can accept the authenticated username from a
proxy-supplied HTTP header instead of managing its own login
sessions. This eliminates the double-login that would otherwise
occur.

Your identity provider does **not** need to act as the reverse proxy
itself. Most IdPs support a **forward auth** mode: your existing
reverse proxy (Traefik, Nginx, Caddy) stays in place and checks each
request with the IdP before forwarding it to Houndarr. The IdP
handles the OIDC / SSO login flow and injects a header with the
authenticated username.

## How forward auth works

1. A request arrives at your reverse proxy (for example Traefik).
2. The proxy asks your IdP (for example Authentik) whether the user
   is authenticated.
3. If not, the IdP redirects the user to its login page (OIDC, SAML,
   whatever the IdP supports).
4. Once authenticated, the IdP tells the proxy to forward the
   request with a header containing the username (for example
   `X-authentik-username`).
5. Houndarr reads that header only when the request comes from an
   address in `HOUNDARR_TRUSTED_PROXIES`. Everyone else receives
   `403 Forbidden`.

## Required configuration

Three settings must all be set together:

| Variable | Description |
|----------|-------------|
| `HOUNDARR_AUTH_MODE=proxy` | Switch from built-in session auth to proxy auth |
| `HOUNDARR_AUTH_PROXY_HEADER` | Header name your proxy sets with the authenticated username |
| `HOUNDARR_TRUSTED_PROXIES` | Your proxy's own IP; requests from other IPs are blocked |

Houndarr refuses to start if `AUTH_MODE=proxy` is set without both
of the other two variables, or when no trusted proxy is an IP address
or subnet. The auth header name cannot contain spaces or a colon, and
cannot be a reserved HTTP header (`Cookie`, `Authorization`, `Host`,
and so on).

:::warning[Expose only the port your proxy sits in front of]

In proxy mode, Houndarr trusts that the proxy has already
authenticated the user. Whoever connects from an address in
`HOUNDARR_TRUSTED_PROXIES` can forge the auth header and sign in under
any name.

List only the proxy's own IP, never a whole Docker network: other
containers are in it, and a visitor to a published port can look like
its gateway. If your proxy runs in Docker and the log names the gateway,
such as `172.30.0.1`, as the refused address, don't list it. Let the
proxy forward to `houndarr:8877` instead. Remove `ports:` from the
Houndarr service as well, since a proxy in Docker doesn't need it. See
[Trusted proxies](/docs/guides/reverse-proxy#trusted-proxies). A proxy
container with `network_mode: host` counts as
[a proxy outside Docker](/docs/guides/reverse-proxy#a-proxy-outside-docker).

:::

## Provider configuration

Every example trusts `172.30.0.250`, the proxy's
[fixed address](/docs/guides/reverse-proxy#give-the-proxy-a-fixed-address).
The Traefik examples call the HTTPS entrypoint `websecure` and the
certificate resolver `letsencrypt`; use the names from your own
Traefik.

<Tabs>
  <TabItem value="authentik" label="Authentik" default>

The most common setup for users who run Traefik as their reverse
proxy and Authentik as their identity provider. Authentik does not
need to be the reverse proxy; Traefik stays in front and delegates
authentication to Authentik via forward auth.

**Step 1: Create the application and its outpost in Authentik.**
In the Authentik admin panel, go to **Applications > Applications**,
click **New Application** and choose **Proxy Provider**. Set the mode
to **Forward auth (single application)** and the **External host** to
`https://houndarr.example.com` (your Houndarr URL).

Then go to **Applications > Outposts**, click **New Outpost** and add
the application to it. Open the new outpost and click **Copy token**;
the token is your `AUTHENTIK_TOKEN` below.

**Step 2: Configure the Traefik ForwardAuth middleware.**
This middleware tells Traefik to check each request with the
Authentik outpost before forwarding it. Give the outpost image the
version of your Authentik server, and replace
`houndarr.example.com` and `authentik.example.com` with your domains.

**Step 3: Apply the middleware to Houndarr and set env vars.**

```yaml
services:
  authentik-proxy:
    image: ghcr.io/goauthentik/proxy:2026.11.1
    environment:
      AUTHENTIK_HOST: https://authentik.example.com
      AUTHENTIK_TOKEN: <token-generated-by-authentik>
    labels:
      traefik.enable: "true"
      traefik.http.routers.authentik.rule: >-
        Host(`houndarr.example.com`) && PathPrefix(`/outpost.goauthentik.io/`)
      traefik.http.routers.authentik.entrypoints: websecure
      traefik.http.routers.authentik.tls.certresolver: letsencrypt
      traefik.http.services.authentik.loadbalancer.server.port: 9000
      traefik.http.middlewares.authentik.forwardauth.address: >-
        http://authentik-proxy:9000/outpost.goauthentik.io/auth/traefik
      traefik.http.middlewares.authentik.forwardauth.trustForwardHeader: "true"
      traefik.http.middlewares.authentik.forwardauth.authResponseHeaders: >-
        X-authentik-username,X-authentik-groups,X-authentik-email
    restart: unless-stopped

  houndarr:
    image: ghcr.io/av1155/houndarr:latest
    labels:
      traefik.enable: "true"
      traefik.http.routers.houndarr.rule: Host(`houndarr.example.com`)
      traefik.http.routers.houndarr.entrypoints: websecure
      traefik.http.routers.houndarr.tls.certresolver: letsencrypt
      traefik.http.routers.houndarr.middlewares: authentik@docker
      traefik.http.services.houndarr.loadbalancer.server.port: 8877
    environment:
      - HOUNDARR_AUTH_MODE=proxy
      - HOUNDARR_AUTH_PROXY_HEADER=X-authentik-username
      - HOUNDARR_TRUSTED_PROXIES=172.30.0.250
      - HOUNDARR_SECURE_COOKIES=true
```

The `authentik@docker` middleware reference on the Houndarr router
tells Traefik to run the forward-auth check before forwarding each
request. Authentik handles the OIDC login flow; once authenticated,
it injects `X-authentik-username` into the forwarded request, and
Houndarr reads it.

For more detail on Authentik's forward auth configuration, see the
[Authentik Traefik docs](https://docs.goauthentik.io/add-secure-apps/providers/proxy/server_traefik/).

  </TabItem>
  <TabItem value="authelia" label="Authelia">

Authelia uses `Remote-User` as its default header. The forward-auth
middleware pattern is similar to Authentik. See the
[Authelia Traefik integration docs](https://www.authelia.com/integration/proxies/traefik/)
for the middleware configuration.

With Traefik already configured to run Authelia forward-auth:

```yaml
services:
  houndarr:
    image: ghcr.io/av1155/houndarr:latest
    labels:
      traefik.enable: "true"
      traefik.http.routers.houndarr.rule: Host(`houndarr.example.com`)
      traefik.http.routers.houndarr.entrypoints: websecure
      traefik.http.routers.houndarr.tls.certresolver: letsencrypt
      traefik.http.routers.houndarr.middlewares: authelia@docker
      traefik.http.services.houndarr.loadbalancer.server.port: 8877
    environment:
      - HOUNDARR_AUTH_MODE=proxy
      - HOUNDARR_AUTH_PROXY_HEADER=Remote-User
      - HOUNDARR_TRUSTED_PROXIES=172.30.0.250
      - HOUNDARR_SECURE_COOKIES=true
```

Without Traefik, the same env vars apply to Houndarr; point your
existing reverse proxy at Authelia and forward the `Remote-User`
header to port 8877. The Nginx tab does this with Authelia.

  </TabItem>
  <TabItem value="oauth2-proxy" label="oauth2-proxy">

oauth2-proxy works as a Traefik ForwardAuth middleware, the same way as
Authentik or Authelia. Add
[your provider's settings](https://oauth2-proxy.github.io/oauth2-proxy/configuration/providers/),
such as the client ID and secret, and who may sign in. Everyone you let
in has full control of Houndarr, so don't allow every email address. It
also needs a cookie secret: `--cookie-secret=` with the output of
`openssl rand -hex 16`.

```yaml
services:
  oauth2-proxy:
    image: quay.io/oauth2-proxy/oauth2-proxy:v7.15.6
    command:
      - --http-address=0.0.0.0:4180
      - --reverse-proxy=true
      - --trusted-proxy-ip=172.30.0.250
      - --upstream=static://202
      - --set-xauthrequest=true
      - --redirect-url=https://houndarr.example.com/oauth2/callback
    labels:
      traefik.enable: "true"
      traefik.http.routers.oauth2-proxy.rule: >-
        Host(`houndarr.example.com`) && PathPrefix(`/oauth2/`)
      traefik.http.routers.oauth2-proxy.entrypoints: websecure
      traefik.http.routers.oauth2-proxy.tls.certresolver: letsencrypt
      traefik.http.services.oauth2-proxy.loadbalancer.server.port: 4180
      traefik.http.middlewares.oauth2-proxy.forwardauth.address: >-
        http://oauth2-proxy:4180/
      traefik.http.middlewares.oauth2-proxy.forwardauth.trustForwardHeader: "true"
      traefik.http.middlewares.oauth2-proxy.forwardauth.authResponseHeaders: >-
        X-Auth-Request-Email
    restart: unless-stopped

  houndarr:
    image: ghcr.io/av1155/houndarr:latest
    labels:
      traefik.enable: "true"
      traefik.http.routers.houndarr.rule: Host(`houndarr.example.com`)
      traefik.http.routers.houndarr.entrypoints: websecure
      traefik.http.routers.houndarr.tls.certresolver: letsencrypt
      traefik.http.routers.houndarr.middlewares: oauth2-proxy@docker
      traefik.http.services.houndarr.loadbalancer.server.port: 8877
    environment:
      - HOUNDARR_AUTH_MODE=proxy
      - HOUNDARR_AUTH_PROXY_HEADER=X-Auth-Request-Email
      - HOUNDARR_TRUSTED_PROXIES=172.30.0.250
      - HOUNDARR_SECURE_COOKIES=true
```

Your name in Houndarr is then your email address. If your provider
sends a username, you can put `X-Auth-Request-Preferred-Username` in
both places instead. `X-Auth-Request-User` is often only an ID.

  </TabItem>
  <TabItem value="nginx" label="Nginx (any IdP)">

If you use Nginx instead of Traefik, configure `auth_request` to
call your IdP's forward-auth endpoint and pass the authenticated
header to Houndarr. With Authelia:

```nginx
server {
    listen 443 ssl;
    server_name houndarr.example.com;

    ssl_certificate /etc/nginx/ssl/cert.pem;
    ssl_certificate_key /etc/nginx/ssl/key.pem;

    location /internal/authelia/authz {
        internal;
        proxy_pass http://authelia:9091/api/authz/auth-request;
        proxy_set_header X-Original-Method $request_method;
        proxy_set_header X-Original-URL $scheme://$host$request_uri;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header Content-Length "";
        proxy_pass_request_body off;
    }

    location / {
        auth_request /internal/authelia/authz;
        auth_request_set $user $upstream_http_remote_user;
        auth_request_set $login $upstream_http_location;
        error_page 401 =302 $login;

        proxy_pass http://houndarr:8877;
        proxy_set_header Remote-User $user;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

```yaml
services:
  houndarr:
    image: ghcr.io/av1155/houndarr:latest
    environment:
      - HOUNDARR_AUTH_MODE=proxy
      - HOUNDARR_AUTH_PROXY_HEADER=Remote-User
      - HOUNDARR_TRUSTED_PROXIES=172.30.0.250
      - HOUNDARR_SECURE_COOKIES=true
```

For another IdP, use the Nginx example from its own docs and set
`HOUNDARR_AUTH_PROXY_HEADER` to a header that example sends on:
`X-authentik-username` for
[Authentik](https://docs.goauthentik.io/add-secure-apps/providers/proxy/server_nginx/),
`X-Email` for
[oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/configuration/integrations/nginx).
oauth2-proxy brings you back to the page you asked for only with
`--whitelist-domain=houndarr.example.com`.

  </TabItem>
</Tabs>

## What changes in proxy mode

| Area | Behavior |
|------|----------|
| Login and setup | Redirected to `/`; no local credentials needed |
| Logout | Clears the CSRF cookie, redirects to `/` |
| Admin > Security | Password form hidden; a read-only card shows the forwarded username and points at this guide |
| Admin > Updates | Unchanged |
| Admin > Maintenance | Unchanged (Reset all instance settings, Clear all logs) |
| Admin > Danger zone | Factory reset asks you to type your proxy username (echoed from the auth header) instead of entering a password |
| Factory reset redirect | Goes to `/` (empty dashboard) instead of `/setup` because `/setup` is not reachable in proxy mode |
| `/api/health` | Still public, no auth required |
| `/api/v1/widget` | Requires `X-Api-Key`; proxy sessions and proxy-auth headers do not authorize it |
| CSRF | Still enforced on mutations via double-submit cookie |
| Startup | Logs the configured auth mode |

See [Admin actions](/docs/guides/admin-actions) for what each button in
Settings > Admin does and when to use it.

## API-key endpoints in proxy mode

Homepage and other external clients can call `/api/v1/widget` with the
Houndarr API key even when `HOUNDARR_AUTH_MODE=proxy`. The widget lane
is separate from the proxy gate so integrations do not need to forward a
browser session or proxy-auth header.

That holds at Houndarr's own address, such as `http://houndarr:8877`
from another container on its network. At your public address the IdP
answers first, also for `/api/health`, until your proxy lets the path
through. For the widget with Traefik, add these labels to Houndarr:

```yaml
traefik.http.routers.houndarr-widget.rule: >-
  Host(`houndarr.example.com`) && Path(`/api/v1/widget`)
traefik.http.routers.houndarr-widget.entrypoints: websecure
traefik.http.routers.houndarr-widget.tls.certresolver: letsencrypt
```

With Nginx, add this location to the server block:

```nginx
location = /api/v1/widget {
    proxy_pass http://houndarr:8877;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

With Caddy, leave the path out of `forward_auth`:

```text
@signin not path /api/v1/widget
forward_auth @signin authelia:9091 {
    # your IdP's lines stay as they are
}
```

A request to `/api/v1/widget` must include `X-Api-Key` with the current
Houndarr API key. A trusted proxy header alone still returns `401` with
`WWW-Authenticate: ApiKey`.

See [API keys](/docs/reference/api-keys),
[Widget API](/docs/reference/widget-api), and
[ADR-0001](https://github.com/av1155/houndarr/blob/main/docs/adr/0001-auth-mode-agnostic-api-key-lane.md)
for the credential split.

## Switching back to built-in auth

Remove `HOUNDARR_AUTH_MODE=proxy` and run `docker compose up -d`;
`docker compose restart` keeps the old settings. Built-in auth takes
effect immediately. When no admin password was ever created, the
setup page appears as on first run.
