<p align="center"><img src="https://raw.githubusercontent.com/lordraw77/infrachat/main/docs/assets/logo-256.png" alt="InfraChat" width="128"></p>

# InfraChat

**Manage your infrastructure by chatting with it.** A web UI (Angular + FastAPI) in front of an LLM agent that talks to your **Proxmox** cluster and your **Linux servers over SSH** through [MCP](https://modelcontextprotocol.io) servers.

![InfraChat](https://raw.githubusercontent.com/lordraw77/infrachat/main/docs/assets/screenshots/chat.png)

- 📖 **Documentation:** https://lordraw77.github.io/infrachat/
- 💻 **Source:** https://github.com/lordraw77/infrachat
- 🗒️ **Changelog:** https://github.com/lordraw77/infrachat/blob/main/CHANGELOG.md

## Features

- Natural-language operations on Proxmox (VMs, containers, storage, backups, cluster) and on several Linux hosts over SSH
- **Streamed answers**, live tool calls and a **Stop** button
- Local **Ollama** (loopback / private network) or **NVIDIA**, plus any OpenAI-compatible provider
- A router that exposes only the tools a request needs
- Everything configurable from the GUI (providers, Proxmox, SSH servers, limits)
- Cap on tool-call rounds, automatic restart of crashed MCP servers
- **Multi-user** with LDAP sign-in (bundled light LDAP server), self-registration, user management and profile/password pages
- **Files and images** in the chat: logs, configs, PDF, Word, screenshots (read by a vision model)
- **Long-term memory** of infrastructure facts learned from the conversations, shared or private, with a graph view, reusable **recipes** and reference **documents**
- A central, append-only **audit trail** of every sign-in, message, model call, tool call and configuration change
- Light and dark themes, private chat history per user with search, copy answer / chat as markdown

## Supported architectures

`linux/amd64` and `linux/arm64`.

## Tags

| Tag | Meaning |
| --- | --- |
| `latest` | The most recent release |
| `X.Y.Z` | An exact release, e.g. `1.1.0` (recommended for production) |
| `X.Y` | The latest patch of a minor version |
| `X` | The latest minor of a major version |

## Quick start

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
docker compose up -d      # then open http://localhost:8765
```

The server starts even without a valid configuration; open **Configuration** in the GUI to set up Ollama or a provider key, Proxmox and your SSH servers. Full instructions: [Getting started](https://lordraw77.github.io/infrachat/getting-started.html).

## Main environment variables

| Variable | Description |
| --- | --- |
| `PROXMOX_MCP_HOST`, `_USER`, `_PASSWORD`, `_TOKEN_ID`, `_TOKEN_SECRET` | Proxmox access |
| `UXMCP_SERVER_<n>_*` | Linux SSH servers (`LABEL`, `HOST`, `PORT`, `USER`, `PASSWORD`, `KEY_PATH`, `SUDO_PASSWORD`, `VMID`, `TAGS`) |
| `PROXMOX_MCP_OLLAMA_HOST` | Ollama endpoint (loopback / private network only) |
| `NVIDIA_API_KEY`, `NVIDIA_MODEL` | NVIDIA cloud provider |
| `INFRACHAT_PROVIDER` | Provider at startup: `ollama` or `nvidia` |
| `INFRACHAT_MAX_TOOL_ROUNDS` | Tool-call rounds per request (default `20`) |
| `INFRACHAT_LLM_TIMEOUT` | Seconds to wait for the model provider (default `600`) |
| `INFRACHAT_STREAMING` | `1` (default) or `0` to disable token streaming |
| `INFRACHAT_LDAP_URL`, `INFRACHAT_LDAP_BIND_PASSWORD` | LDAP directory for sign-in (the compose file runs lldap) |
| `INFRACHAT_ALLOWED_ORIGINS` | Browser origins accepted behind a reverse proxy |

See the [configuration reference](https://lordraw77.github.io/infrachat/configuration.html) for the complete list.

## ⚠️ Security

InfraChat can run commands on your servers. Users sign in with an LDAP account (bundled lldap); everyone who can sign in can do everything, so close self-registration when done and keep it on a trusted network or behind HTTPS. Everything is recorded in the audit trail. Mounting `/var/run/docker.sock` gives the container control over the host's Docker daemon. Use least-privilege Proxmox tokens and SSH users. Read the [security guide](https://lordraw77.github.io/infrachat/security.html).
