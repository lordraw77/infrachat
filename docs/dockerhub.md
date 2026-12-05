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
- Light and dark themes, chat history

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
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock   # MCP servers run on the host's Docker daemon
      - infrachat-data:/app/data                    # chat history
      - ./.env:/app/.env                            # editable from the GUI
      - ${HOME}/.ssh:/root/.ssh:ro
volumes:
  infrachat-data:
```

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
| `INFRACHAT_STREAMING` | `1` (default) or `0` to disable token streaming |
| `INFRACHAT_ALLOWED_ORIGINS` | Browser origins accepted behind a reverse proxy |

See the [configuration reference](https://lordraw77.github.io/infrachat/configuration.html) for the complete list.

## ⚠️ Security

InfraChat has **no authentication** and can run commands on your servers. Never expose it to the internet: restrict access at the network level or put it behind an authenticating reverse proxy. Mounting `/var/run/docker.sock` gives the container control over the host's Docker daemon. Use least-privilege Proxmox tokens and SSH users. Read the [security guide](https://lordraw77.github.io/infrachat/security.html).
