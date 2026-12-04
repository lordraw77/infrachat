# InfraChat

Manage your infrastructure by chatting with it. InfraChat is a web UI (Angular + FastAPI) in front of an LLM agent that talks to your **Proxmox** cluster and your **Linux servers over SSH** through [MCP](https://modelcontextprotocol.io) servers.

For each request, a router decides which MCP domain is needed (Proxmox, Linux, or both) and exposes only those tools to the model.

## Features

- Natural-language operations on Proxmox (VMs, containers, storage, backups, cluster) and on multiple Linux hosts via SSH
- Pluggable LLM providers: **Ollama** (local / private LAN) or **NVIDIA** cloud API, plus custom OpenAI-compatible providers
- Chat history, streaming responses, stop button, light/dark themes
- Configuration page: edit providers, Proxmox credentials and SSH servers from the GUI (writes to `.env`)
- MCP servers run as Docker containers launched on demand

## Architecture

```
Browser (Angular)  ──►  server.py (FastAPI)  ──►  mcp_agent.py (router + LLM loop)
                                                   ├─ Proxmox MCP (docker run -i)
                                                   └─ Linux SSH MCP (docker run -i)
```

| Path | Purpose |
| --- | --- |
| `server.py` | FastAPI backend: chat streaming, provider/model selection, config API, serves the built frontend |
| `mcp_agent.py` | Agent core: MCP process management, domain router, tool-calling loop |
| `config_store.py` | Reads/writes `.env` in place, preserving comments and ordering |
| `frontend/` | Angular app (chat and configuration pages) |

## Quick start (Docker)

```bash
cp .env.example .env      # then fill in your values
docker compose up -d --build
```

Open <http://localhost:8765>.

The compose file mounts the host Docker socket (so MCP containers run on the host daemon), your `~/.ssh` directory (read-only) and a volume for chat history.

## Run without Docker

```bash
pip install -r requirements.txt
cd frontend && npm install && npx ng build && cd ..
python3 server.py --host 127.0.0.1 --port 8765 --provider ollama
```

For frontend development: `cd frontend && npm start` (proxies API calls using `proxy.conf.json`).

## Configuration

All settings live in `.env` (see [.env.example](.env.example)) and can be edited from the GUI.

| Variable | Description |
| --- | --- |
| `PROXMOX_MCP_*` | Proxmox host, port, user, password, SSL verification |
| `UXMCP_SERVER_<n>_*` | Linux SSH servers: `LABEL`, `HOST`, `PORT`, `USER`, `PASSWORD`, `KEY_PATH`, `SUDO_PASSWORD`, `VMID`, `TAGS` |
| `UXMCP_MCP_DOCKER_IMAGE` | Docker image of the Linux SSH MCP server |
| `PROXMOX_MCP_OLLAMA_HOST`, `UXMCP_MCP_OLLAMA_HOST` | Ollama endpoint |
| `NVIDIA_API_KEY`, `NVIDIA_MODEL` | NVIDIA cloud provider |
| `INFRACHAT_PROVIDER` | Default provider: `ollama` or `nvidia` |
| `INFRACHAT_PUBLISH_PORT` | Host port published by Docker (default `8765`) |
| `INFRACHAT_HOST`, `INFRACHAT_PORT` | Bind address and port of the server |
| `INFRACHAT_DATA` | Directory for chat history |
| `INFRACHAT_MCP_NETWORK` | Docker network for MCP containers (e.g. `host`) |
| `INFRACHAT_MCP_INIT_TIMEOUT` | MCP startup timeout in seconds (default `300`) |
| `INFRACHAT_MAX_TOOL_ROUNDS` | Max tool-call rounds per request before the agent is stopped (default `20`, editable in Configuration → General) |
| `INFRACHAT_ALLOWED_ORIGINS` | Comma-separated browser origins accepted behind a reverse proxy that rewrites `Host` (editable in Configuration → General) |
| `INFRACHAT_PROVIDER_<NAME>_BASE_URL` | Custom OpenAI-compatible provider |

## Versioning

InfraChat follows [semantic versioning](https://semver.org). The current version is in the [VERSION](VERSION) file; it is shown in the GUI, reported by `/api/status` and stored in the image label `org.opencontainers.image.version`. Docker images are tagged with the exact version (`lordraw/infrachat:1.0.0`) and `latest`, and each release has a matching git tag (`v1.0.0`).

## Behind a reverse proxy

InfraChat rejects state-changing requests whose `Origin` header does not match the `Host` it receives (CSRF / DNS-rebinding protection). Either make the proxy forward the original host (nginx: `proxy_set_header Host $host;`, Caddy and Traefik do it by default) or list the public URL in `INFRACHAT_ALLOWED_ORIGINS`. Do not trust `X-Forwarded-Host` for this: page scripts can set it.

## Security notes

- InfraChat has **no authentication**. Never expose it to the internet; restrict access at the network level or put it behind an authenticating reverse proxy.
- Ollama is only accepted on loopback or private-network hosts.
- The agent can run commands on your servers and manage your Proxmox cluster. Review what it does, and use least-privilege accounts and API users.
- `.env` contains credentials: keep it out of version control (already in `.gitignore`).
- Mounting `/var/run/docker.sock` gives the container control over the host's Docker daemon.

## Migrating from the old name

The project was previously called `mcpgui`. Environment variables prefixed `MCPGUI_` are now `INFRACHAT_`, the container and volume are named `infrachat` / `infrachat-data`, and the theme key in browser storage changed (the theme preference resets once).
