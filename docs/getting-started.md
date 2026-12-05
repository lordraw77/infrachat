# Getting started

## Requirements

- A host with **Docker** (and Docker Compose v2). Images are published for `linux/amd64` and `linux/arm64`.
- For Proxmox: the address of a node and either a user with a password or, better, an **API token**.
- For Linux servers: SSH access (password or key) to each host you want to manage.
- An LLM: a running [Ollama](https://ollama.com) on your network, or an API key for a cloud provider.

## Install with Docker Compose

1. Create a folder and a `docker-compose.yml`:

   ```yaml
   services:
     infrachat:
       image: lordraw/infrachat:latest        # or pin a version, e.g. lordraw/infrachat:1.1.0
       container_name: infrachat
       restart: unless-stopped
       ports:
         - "8765:8765"
       env_file: .env
       environment:
         INFRACHAT_DATA: /app/data
       volumes:
         # InfraChat starts the MCP servers as sibling containers on the host's Docker daemon
         - /var/run/docker.sock:/var/run/docker.sock
         - infrachat-data:/app/data          # chat history
         - ./.env:/app/.env                  # lets the GUI edit the configuration
         - ${HOME}/.ssh:/root/.ssh:ro        # SSH keys for the Linux MCP (optional)

   volumes:
     infrachat-data:
   ```

2. Create a minimal `.env` (everything can be changed later from the GUI):

   ```ini
   # LLM: local Ollama...
   PROXMOX_MCP_OLLAMA_HOST=http://192.168.1.50:11434
   # ...or a cloud provider
   # NVIDIA_API_KEY=nvapi-...

   # Proxmox
   PROXMOX_MCP_HOST=pve01.example.lan
   PROXMOX_MCP_USER=root@pam
   PROXMOX_MCP_PASSWORD=...
   PROXMOX_MCP_VERIFY_SSL=false

   # One Linux server (add UXMCP_SERVER_2_*, UXMCP_SERVER_3_*, ...)
   UXMCP_SERVER_1_LABEL=web-01
   UXMCP_SERVER_1_HOST=10.0.10.11
   UXMCP_SERVER_1_USER=deploy
   UXMCP_SERVER_1_PASSWORD=...
   ```

   The file must exist and be **writable** (it is bind-mounted read/write), otherwise the configuration page is read-only. The complete list is in [Configuration](configuration.md#environment-variables) and in [`.env.example`](https://github.com/lordraw77/infrachat/blob/main/.env.example).

3. Start it:

   ```bash
   docker compose up -d
   ```

4. Open <http://localhost:8765>.

The server **keeps running even if no MCP server can start** (wrong credentials, Docker unreachable, image not pulled yet). Open **Configuration** to fix the problem: see [Troubleshooting](troubleshooting.md).

## Use a Proxmox API token (recommended)

A token limits what InfraChat can do. In Proxmox: *Datacenter > Permissions > API Tokens*, create a token for a dedicated user, and give that user only the roles you need (for example `PVEAuditor` for read-only access). Then fill in **Token ID** and **Token secret** in *Configuration > Proxmox*. See [Security](security.md) for the reasoning.

## Run from source (no Docker for InfraChat itself)

You still need Docker to run the MCP servers.

```bash
git clone https://github.com/lordraw77/infrachat.git && cd infrachat
cp .env.example .env                 # then edit it
pip install -r requirements.txt
cd frontend && npm install && npx ng build && cd ..
python3 server.py --host 127.0.0.1 --port 8765 --provider ollama
```

For frontend development: `cd frontend && npm start` (proxies API calls to the backend, see `proxy.conf.json`).

## Upgrade

```bash
docker compose pull && docker compose up -d
```

Your `.env` and the `infrachat-data` volume (chat history) are kept. Each release is listed in the [Changelog](changelog.md).

## Next steps

Take the tour in the [User guide](user-guide.md).
