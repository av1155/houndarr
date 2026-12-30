---
sidebar_position: 3
title: Reverse Proxy
description: Run Houndarr behind Nginx, Caddy, or Traefik with HTTPS termination.
---

# Reverse Proxy

Plain HTTP only: TLS termination is the reverse proxy's job. For any
network access beyond localhost, run Houndarr behind a proxy that
handles HTTPS.

For SSO setups (Authentik, Authelia, oauth2-proxy), see
[SSO Proxy Auth](/docs/guides/sso-proxy-auth). This page covers the
plain-TLS case.

## Required settings

When running behind a reverse proxy with HTTPS:

1. Set `HOUNDARR_SECURE_COOKIES=true` so session cookies require
   HTTPS.
2. Set `HOUNDARR_TRUSTED_PROXIES` to your proxy's own IP so the login
   rate limiter sees real client IPs via `X-Forwarded-For`. The
   examples use `172.30.0.250`;
   [give your proxy a fixed address](#give-the-proxy-a-fixed-address)
   first.
3. Proxy all traffic to `http://houndarr:8877`. When the proxy runs in
   Docker too, remove `ports:` from the Houndarr service, so nobody can
   go around the proxy.

Without `HOUNDARR_SECURE_COOKIES=true`, session cookies and login
credentials travel in cleartext on the wire. Full details in
[Credential Handling](/docs/security/credential-handling#cookies).

## Example: Nginx

```nginx
server {
    listen 443 ssl;
    server_name houndarr.example.com;

    ssl_certificate /etc/nginx/ssl/cert.pem;
    ssl_certificate_key /etc/nginx/ssl/key.pem;

    location / {
        proxy_pass http://houndarr:8877;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Keep the `X-Forwarded-For` line: Houndarr reads the visitor's address
from it. Nginx looks up `houndarr` only when it starts. If pages stop
loading after you update Houndarr, run `nginx -s reload` in the Nginx
container.

## Example: Caddy

```text
houndarr.example.com {
    reverse_proxy houndarr:8877
}
```

Caddy handles HTTPS automatically and sets appropriate forwarding
headers.

## Example: Traefik (Docker labels)

```yaml
services:
  houndarr:
    image: ghcr.io/av1155/houndarr:latest
    labels:
      - "traefik.enable=true"
      - "traefik.http.routers.houndarr.rule=Host(`houndarr.example.com`)"
      - "traefik.http.routers.houndarr.entrypoints=websecure"
      - "traefik.http.routers.houndarr.tls.certresolver=letsencrypt"
      - "traefik.http.services.houndarr.loadbalancer.server.port=8877"
    environment:
      - HOUNDARR_SECURE_COOKIES=true
      - HOUNDARR_TRUSTED_PROXIES=172.30.0.250
```

## Serving from a sub-path

To reach Houndarr at `https://example.com/houndarr` instead of its
own hostname, set `HOUNDARR_URL_BASE=/houndarr`. Pages, links,
redirects and assets then carry the prefix. Houndarr answers with or
without it, so the proxy can pass the prefix through or strip it, and
requests straight to port 8877 (the container health check,
Kubernetes probes, the [Homepage widget](/docs/guides/homepage-integration))
keep working unprefixed.

Nginx, passing the prefix through:

```nginx
location /houndarr/ {
    proxy_pass http://houndarr:8877;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

To strip the prefix, write `proxy_pass http://houndarr:8877/;` with
the trailing slash. Keep the slash at the end of `location /houndarr/`
too, so the block doesn't also catch paths such as `/houndarr-old`.

Caddy, passing the prefix through, or stripping it with `handle_path`:

```text
example.com {
    redir /houndarr /houndarr/
    reverse_proxy /houndarr/* houndarr:8877
}
```

```text
example.com {
    redir /houndarr /houndarr/
    handle_path /houndarr/* {
        reverse_proxy houndarr:8877
    }
}
```

Traefik, passing the prefix through:

```yaml
labels:
  - "traefik.http.routers.houndarr.rule=Host(`example.com`) && (Path(`/houndarr`) || PathPrefix(`/houndarr/`))"
```

`PathPrefix` alone matches any path that starts with the string, such
as `/houndarr-old`, which is why the rule pairs `Path` with the
slash-ended prefix. To strip it, add a `StripPrefix` middleware to the
same router:

```yaml
labels:
  - "traefik.http.routers.houndarr.rule=Host(`example.com`) && (Path(`/houndarr`) || PathPrefix(`/houndarr/`))"
  - "traefik.http.middlewares.houndarr-strip.stripprefix.prefixes=/houndarr"
  - "traefik.http.routers.houndarr.middlewares=houndarr-strip"
```

The prefix comes only from `HOUNDARR_URL_BASE`; Houndarr ignores
`X-Forwarded-Prefix`. It can't start with a path Houndarr already
serves, such as `/api` or `/settings`, and Houndarr refuses to start
when the value isn't a plain path. A sub-path shares cookies with every other app on the hostname;
see [Credential Handling](/docs/security/credential-handling#cookies).

## Trusted proxies

The `HOUNDARR_TRUSTED_PROXIES` variable accepts a comma-separated
list of IP addresses or CIDR subnets, not host names. For a request
from one of them, Houndarr takes the visitor's address from the
`X-Forwarded-For` header: the last entry that isn't a trusted proxy
itself. The limit on failed sign-ins counts that address. Houndarr
ignores `FORWARDED_ALLOW_IPS`.

List every proxy on the way, including a [CDN](#behind-a-cdn) in front
of your own proxy. Otherwise the CDN's address counts for everyone
behind it. A proxy on the same machine that connects to `localhost` or
`127.0.0.1`, without Docker in between, comes from `127.0.0.1`.

Leave everyone else out. A visitor whose own address is in the list
can claim any other address, so never list a whole Docker network. Your
other containers are in it, and Docker shows some visitors as its
gateway, such as `172.30.0.1`.

With [proxy sign-in](/docs/guides/sso-proxy-auth), list only the proxy
that connects to Houndarr. Every address in the list can sign in under
any name.

When no trusted proxies are configured (the default), the
`X-Forwarded-For` header is ignored entirely, preventing IP
spoofing.

### Give the proxy a fixed address

Docker can give a container another address each time it starts. Put
the proxy and Houndarr on a network with its own range, and choose the
proxy's address yourself:

```yaml
services:
  nginx:
    image: nginx:alpine
    restart: unless-stopped
    ports:
      - "443:443"
    volumes:
      - ./houndarr.conf:/etc/nginx/conf.d/houndarr.conf:ro
      - ./ssl:/etc/nginx/ssl:ro
    networks:
      proxy:
        ipv4_address: 172.30.0.250

  houndarr:
    image: ghcr.io/av1155/houndarr:latest
    container_name: houndarr
    restart: unless-stopped
    volumes:
      - ./data:/data
    environment:
      - HOUNDARR_SECURE_COOKIES=true
      - HOUNDARR_TRUSTED_PROXIES=172.30.0.250
    networks:
      - proxy

networks:
  proxy:
    name: proxy
    ipam:
      config:
        - subnet: 172.30.0.0/24
```

`houndarr.conf` is the [Nginx example](#example-nginx). Another proxy
takes the same `networks:` lines. Let it forward to `houndarr:8877`: if
it goes through the server's own address, Houndarr sees Docker's gateway
in place of the proxy. If the proxy serves other apps too, put them on
this network as well.

Any private range that no other network uses will do. Docker hands out
addresses from the start of the range, so pick one near the end.

If the proxy has a Compose file of its own, keep the network there, and
in Houndarr's file write `external: true` in place of the `ipam:` lines.

Houndarr is in this network only. If it reaches Sonarr or another app by
container name, add the network they share, such as `default`, but keep
the proxy out of that one. With Traefik, also give Houndarr the label
`traefik.docker.network=proxy`, like every app that is in two networks.
Without it Traefik picks one of them at random, and the app can stop
answering after a restart.

Docker can't give a range to a network you already have: Compose stops
the proxy and then fails. Run `docker compose down` for every app on
that network first. If the network is still there, remove it with
`docker network rm` and its name. Then start the proxy, and the other
apps after it.

### A proxy outside Docker

When the proxy runs on the Docker host itself, or in a container with
`network_mode: host`, Houndarr sees it as the network's gateway,
`172.30.0.1` in the example above. List that address, and publish the
port to that machine only. Otherwise some visitors to the port come from
the gateway too:

```yaml
ports:
  - "127.0.0.1:8877:8877"
```

The proxy then forwards to `http://127.0.0.1:8877`. Any other program
on that machine can do the same: with
[proxy sign-in](/docs/guides/sso-proxy-auth) it can sign in under any
name, and with Houndarr's own it gets unlimited tries.

### Behind a CDN

With Houndarr's own sign-in, add the CDN's ranges to
`HOUNDARR_TRUSTED_PROXIES`, after your proxy's IP. Caddy and Traefik
drop the CDN's `X-Forwarded-For` unless you name the ranges there too,
here `203.0.113.0/24`.

Caddy, at the top of the Caddyfile:

```text
{
    servers {
        trusted_proxies static 203.0.113.0/24
    }
}
```

Traefik, in its `command:`:

```yaml
- "--entrypoints.websecure.forwardedheaders.trustedips=203.0.113.0/24"
```

### Nginx Proxy Manager

Nginx Proxy Manager believes a made-up `X-Real-IP` header from your
home network and from the CDNs it knows, which gets a visitor around
the limit on failed sign-ins. To stop that, edit Houndarr's proxy host,
open the gear tab (**Advanced** in older versions) and add this line
under **Custom Nginx Configuration**:

```nginx
set_real_ip_from 127.0.0.1;
```

When you serve Houndarr from a sub-path, leave **Cache Assets** off, or
its pages lose their styles.
