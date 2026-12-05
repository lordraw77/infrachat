# Behind a reverse proxy

InfraChat refuses state-changing requests (sending a message, saving the configuration, ...) whose browser `Origin` does not match the `Host` header it receives. This protects against cross-site request forgery and DNS rebinding, which matters because InfraChat has no login.

A reverse proxy that **rewrites `Host`** breaks that check: the page loads, but sending a message or saving fails with `origin not allowed`.

You have two ways to fix it.

## Option 1: forward the original host (preferred)

Keep the check strict and make the proxy pass the public host name.

**nginx**

```nginx
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header Host $host;          # <- the important line
    proxy_http_version 1.1;
    proxy_buffering off;                  # needed for streamed answers
    proxy_read_timeout 3600s;             # long-running requests
}
```

**Caddy** and **Traefik** forward the original `Host` by default:

```caddyfile
chat.example.com {
    reverse_proxy 127.0.0.1:8765 {
        flush_interval -1
    }
}
```

> If the public site uses a non-default port, `$host` drops it. Use `proxy_set_header Host $http_host;` so that the port is kept and matches the browser's `Origin`.

## Option 2: list the public origin

If you cannot change the proxy, tell InfraChat which origin to accept: *Configuration > General > Allowed origins*, or in `.env`:

```ini
INFRACHAT_ALLOWED_ORIGINS=https://chat.example.com
```

Several origins are separated by commas. Each one must be a bare origin (`scheme://host[:port]`, no path).

> **Locked out?** The GUI cannot save the setting if the proxy already blocks it. Set the variable in `.env` and restart, or open InfraChat directly on its own address and port to change it.

## Why not `X-Forwarded-Host`?

It would be convenient to trust that header, but a page controlled by an attacker can set it from JavaScript, which would defeat the protection. InfraChat ignores it on purpose.

## Streaming and timeouts

Answers are streamed with Server-Sent Events. Make sure the proxy does not buffer responses (`proxy_buffering off` in nginx; InfraChat also sends `X-Accel-Buffering: no`) and does not cut idle connections too early. An agent turn can take minutes when it runs long tools.

Also put **authentication** in front of InfraChat: see [Security](security.md).
