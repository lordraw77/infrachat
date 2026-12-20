<p align="center"><img src="docs/assets/logo-256.png" alt="InfraChat logo" width="128"></p>

<h1 align="center">InfraChat</h1>

<p align="center"><b>Manage your infrastructure by chatting with it.</b></p>

<p align="center">
  <a href="https://github.com/lordraw77/infrachat/actions/workflows/ci.yml"><img src="https://github.com/lordraw77/infrachat/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/lordraw77/infrachat/releases"><img src="https://img.shields.io/github/v/release/lordraw77/infrachat" alt="Release"></a>
  <a href="https://hub.docker.com/r/lordraw/infrachat"><img src="https://img.shields.io/docker/pulls/lordraw/infrachat" alt="Docker pulls"></a>
  <a href="https://lordraw77.github.io/infrachat/"><img src="https://img.shields.io/badge/docs-site-00ff66" alt="Documentation"></a>
</p>

![InfraChat demo: a request routed to Proxmox and Linux, live tool calls, the answer, the audit trail and the configuration page](docs/assets/demo.gif)

InfraChat is a web UI (Angular + FastAPI) in front of an LLM agent that talks to your **Proxmox** cluster and your **Linux servers over SSH** through [MCP](https://modelcontextprotocol.io) servers. For each request, a router decides which MCP domain is needed (Proxmox, Linux, or both) and exposes only those tools to the model.

📖 **Documentation:** <https://lordraw77.github.io/infrachat/> · also available as the [GitHub wiki](https://github.com/lordraw77/infrachat/wiki)

## Features

- Natural-language operations on Proxmox (VMs, containers, storage, backups, cluster) and on multiple Linux hosts via SSH
- **Streamed answers** (token by token), live tool calls each labelled with what it is for, and a **Stop** button that interrupts slow models and tools
- Pluggable LLM providers: **Ollama** (local / private LAN) or **NVIDIA** cloud API, plus any OpenAI-compatible provider
- Configuration page with tabs (General, MCP servers, LLM providers, Proxmox, SSH servers): everything is editable from the GUI and written to `.env`
- Cap on tool-call rounds per request; crashed MCP servers are detected and restarted automatically
- **Multi-user**: LDAP sign-in (a light LDAP server, lldap, is part of the compose file; any LDAP server works), self-registration from the portal, a user-management page, profile and password change. No internal permissions: if you can sign in you can do everything
- **Files and images in the chat**: attach (📎, paste or drop) logs, configs, PDF, Word files and screenshots; text is added to the message, images are read by a vision model (e.g. `qwen3-vl` on Ollama), so any chat model can use them
- **Long-term memory**: facts about your infrastructure (IPs, DNS, proxies, roles, services, config paths) learned from the conversations, including the old ones, and given to the model when a request mentions them; shared or private, editable, with a graph view; **recipes** (reusable configuration procedures the model writes and replays on other servers) and **documents** (e.g. a proxy's CA certificate)
- **Prompt library**: the requests you send often, with `[variables]` (required `[host]`, optional `[service?]`, defaults `[port=5432]`, numbers, choices, one or several SSH servers `[hosts+:@server]`) extracted when the prompt is saved and filled in from a form; recalled with `/` in the chat, saved from a message, written by the model from a description, or made generic from a request written for one host (**🪄**, without the model: host names, addresses, sizes, users and passwords become variables, chosen in a preview), six examples to start from
- **Internet for the model** (opt-in): web search through a bundled, private **SearXNG**, reading documentation and release notes, and the **latest versions and end-of-life dates** of products (endoflife.date), so *"upgrade PostgreSQL to the latest version"* starts from current facts
- A central, append-only **audit trail** (who signed in, what was asked, every model and tool call with arguments and result, every configuration change), searchable and exportable
- Per-user chat history with search, copy of an answer or of the whole chat as markdown, light/dark themes, works behind a reverse proxy
- Multi-architecture Docker image (`linux/amd64`, `linux/arm64`)

## Architecture

```
Browser (Angular)  ──►  server.py (FastAPI)  ──►  mcp_agent.py (router + LLM loop)
                                                   ├─ Proxmox MCP (docker run -i)
                                                   └─ Linux SSH MCP (docker run -i)
```

| Path | Purpose |
| --- | --- |
| `server.py` | FastAPI backend: chat streaming (SSE), provider/model selection, config API, serves the built frontend |
| `mcp_agent.py` | Agent core: MCP process management, domain router, tool registry, tool-calling loop |
| `config_store.py` | Reads/writes `.env` in place, preserving comments and ordering |
| `directory.py` | LDAP: sign-in, user list, create/edit/delete users, passwords |
| `web.py` | Internet tools for the model: web search (SearXNG), page reading, software versions (endoflife.date) |
| `prompts.py` | Prompt library: `[variable]` parser, validation, rendering, make generic, generator request, example prompts |
| `llmlog.py` | Log lines of every call to the model provider, log level (`INFRACHAT_LOG_LEVEL`) |
| `store.py` | SQLite: login sessions and the append-only audit trail |
| `cache.py` | Memory or Redis cache for routing decisions and the model list |
| `frontend/` | Angular app (chat and configuration pages) |
| `docs/` | Documentation: source of the docs site and of the wiki |
| `tests/` | pytest suite (no Docker or LLM needed) |
| `scripts/` | Demo server, screenshot generator, site/wiki/Docker Hub tooling |

## Quick start (Docker)

```bash
docker pull lordraw/infrachat:latest        # or pin a version, e.g. lordraw/infrachat:1.4.0
```

Create a `.env` (start from [`.env.example`](.env.example)) and this `docker-compose.yml`:

```yaml
services:
  infrachat:
    image: lordraw/infrachat:latest
    container_name: infrachat
    restart: unless-stopped
    ports:
      - "8765:8765"
    env_file: .env
    environment:
      INFRACHAT_DATA: /app/data
      INFRACHAT_REDIS_URL: ${INFRACHAT_REDIS_URL:-redis://redis:6379/0}
      INFRACHAT_LDAP_URL: ${INFRACHAT_LDAP_URL:-ldap://lldap:3890}
      INFRACHAT_LDAP_BASE_DN: ${INFRACHAT_LDAP_BASE_DN:-dc=infrachat,dc=local}
    depends_on: [redis, lldap]
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock   # MCP containers run on the host's Docker daemon
      - infrachat-data:/app/data                    # chats, sessions, audit trail
      - ./.env:/app/.env                            # editable from the GUI
      - ${HOME}/.ssh:/root/.ssh:ro
  lldap:                                            # user directory (light LDAP server)
    image: lldap/lldap:v0.6.4
    restart: unless-stopped
    environment:
      LLDAP_JWT_SECRET: ${LLDAP_JWT_SECRET:?set it in .env}
      LLDAP_KEY_SEED: ${LLDAP_KEY_SEED:?set it in .env}
      LLDAP_LDAP_BASE_DN: ${INFRACHAT_LDAP_BASE_DN:-dc=infrachat,dc=local}
      LLDAP_LDAP_USER_PASS: ${INFRACHAT_LDAP_BIND_PASSWORD:?set it in .env}
    volumes:
      - lldap-data:/data
  redis:                                            # cache
    image: redis:7.4-alpine
    restart: unless-stopped
    command: ["redis-server", "--save", "", "--appendonly", "no", "--maxmemory", "64mb", "--maxmemory-policy", "allkeys-lru"]
volumes:
  infrachat-data:
  lldap-data:
```

Put three secrets in `.env` (`openssl rand -hex 24` for each): `INFRACHAT_LDAP_BIND_PASSWORD`, `LLDAP_JWT_SECRET`, `LLDAP_KEY_SEED`. Then open the page and choose **Create account**.

```bash
docker compose up -d
```

Open <http://localhost:8765>. The server starts even if no MCP can start yet, so you can finish the setup from the **Configuration** page. To build the image from source instead: `docker compose up -d --build` with this repository's [docker-compose.yml](docker-compose.yml).

Step-by-step instructions: [Getting started](https://lordraw77.github.io/infrachat/getting-started.html).

## Run without Docker

```bash
pip install -r requirements.txt
cd frontend && npm ci && npx ng build && cd ..
python3 server.py --host 127.0.0.1 --port 8765 --provider ollama
```

Docker is still needed to run the MCP servers. For frontend development: `cd frontend && npm start` (proxies API calls using `proxy.conf.json`).

## Configuration

All settings live in `.env` (see [.env.example](.env.example)) and can be edited from the GUI. The most common ones:

| Variable | Description |
| --- | --- |
| `PROXMOX_MCP_*` | Proxmox host, port, user, password / API token, SSL verification |
| `UXMCP_SERVER_<n>_*` | Linux SSH servers: `LABEL`, `HOST`, `PORT`, `USER`, `PASSWORD`, `KEY_PATH`, `SUDO_PASSWORD`, `VMID`, `TAGS` |
| `UXMCP_MCP_DOCKER_IMAGE` | Docker image of the Linux SSH MCP server |
| `PROXMOX_MCP_OLLAMA_HOST`, `UXMCP_MCP_OLLAMA_HOST` | Ollama endpoint |
| `NVIDIA_API_KEY`, `NVIDIA_MODEL` | NVIDIA cloud provider |
| `INFRACHAT_PROVIDER` | Default provider: `ollama` or `nvidia` |
| `INFRACHAT_LDAP_URL`, `INFRACHAT_LDAP_BIND_PASSWORD`, `LLDAP_JWT_SECRET`, `LLDAP_KEY_SEED` | Sign-in directory (bundled lldap) and its secrets |
| `INFRACHAT_ALLOW_REGISTRATION`, `INFRACHAT_SESSION_MINUTES`, `INFRACHAT_AUTH` | Self-registration, session length, `off` to disable sign-in |
| `INFRACHAT_MAX_TOOL_ROUNDS` | Max tool-call rounds per request before the agent is stopped (default `20`) |
| `INFRACHAT_LLM_TIMEOUT` | Seconds to wait for the model provider (default `600`) |
| `INFRACHAT_STREAMING` | `1` (default) streams the answer token by token, `0` disables it |
| `INFRACHAT_LOG_LEVEL` | `info` (default): every model call and tool run in the log; `debug`: also API requests and masked previews |
| `INFRACHAT_ALLOWED_ORIGINS` | Browser origins accepted behind a reverse proxy that rewrites `Host` |
| `INFRACHAT_MEMORY`, `INFRACHAT_MEMORY_PROVIDER`, `INFRACHAT_MEMORY_MODEL` | Long-term memory on/off (default on) and the model that extracts facts |
| `INFRACHAT_VISION_PROVIDER`, `INFRACHAT_VISION_MODEL`, `INFRACHAT_ATTACH_CHARS` | Model that reads attached images (default automatic) and characters of attached files per message |
| `INFRACHAT_PUBLISH_PORT` | Host port published by Docker (default `8765`) |
| `INFRACHAT_HOST`, `INFRACHAT_PORT` | Bind address and port of the server |
| `INFRACHAT_DATA` | Directory for chat history |
| `INFRACHAT_MCP_NETWORK` | Docker network for MCP containers (e.g. `host`) |
| `INFRACHAT_MCP_INIT_TIMEOUT` | MCP startup timeout in seconds (default `300`) |
| `INFRACHAT_PROVIDER_<NAME>_BASE_URL` | Custom OpenAI-compatible provider |

The full reference is in the [configuration guide](https://lordraw77.github.io/infrachat/configuration.html).

## Behind a reverse proxy

InfraChat rejects state-changing requests whose `Origin` header does not match the `Host` it receives (CSRF / DNS-rebinding protection). Either make the proxy forward the original host (nginx: `proxy_set_header Host $host;`, Caddy and Traefik do it by default) or list the public URL in `INFRACHAT_ALLOWED_ORIGINS`. Do not trust `X-Forwarded-Host` for this: page scripts can set it. Details: [Reverse proxy](https://lordraw77.github.io/infrachat/reverse-proxy.html).

## Security notes

- Users sign in with an **LDAP account** (bundled lldap, or your own server); there are no roles, so everyone who can sign in can do everything. Close self-registration once your people have accounts, and never expose InfraChat to the internet without HTTPS or a VPN. Everything is recorded in the **audit trail**.
- Ollama is only accepted on loopback or private-network hosts.
- The agent can run commands on your servers and manage your Proxmox cluster. Review what it does, and use least-privilege accounts and API users.
- `.env` contains credentials: keep it out of version control (already in `.gitignore`).
- Mounting `/var/run/docker.sock` gives the container control over the host's Docker daemon.

More in the [security guide](https://lordraw77.github.io/infrachat/security.html).

## Versioning and releases

InfraChat uses [semantic versioning](https://semver.org). The version is in [`VERSION`](VERSION), shown in the GUI and returned by `/api/status`. Every `vX.Y.Z` tag triggers a workflow that tests, builds and pushes the multi-architecture image to [Docker Hub](https://hub.docker.com/r/lordraw/infrachat) (`X.Y.Z`, `X.Y`, `X`, `latest`), refreshes its overview and creates the [GitHub Release](https://github.com/lordraw77/infrachat/releases). See the [changelog](CHANGELOG.md) and the [roadmap](ROADMAP.md).

## Development

```bash
pip install -r requirements-dev.txt
python3 -m pytest
```

The [development guide](https://lordraw77.github.io/infrachat/development.html) covers the test suite, regenerating the documentation screenshots with the demo server, the CI workflows and how to cut a release.

## Migrating from the old name

The project was previously called `mcpgui`. Environment variables prefixed `MCPGUI_` are now `INFRACHAT_`, the container and volume are named `infrachat` / `infrachat-data`, and the theme key in browser storage changed (the theme preference resets once).
