# Getting started

## Requirements

- A host with **Docker** (and Docker Compose v2). Images are published for `linux/amd64` and `linux/arm64`.
- For Proxmox: the address of a node and either a user with a password or, better, an **API token**.
- For Linux servers: SSH access (password or key) to each host you want to manage.
- An LLM: a running [Ollama](https://ollama.com) on your network, or an API key for a cloud provider.

## Install with Docker Compose

1. Create a folder and a `docker-compose.yml` (or take the one in the [repository](https://github.com/lordraw77/infrachat/blob/main/docker-compose.yml)):

   ```yaml
   services:
     infrachat:
       image: lordraw/infrachat:latest        # or pin a version, e.g. lordraw/infrachat:1.4.0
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
       depends_on: [redis, lldap, searxng]
       volumes:
         # InfraChat starts the MCP servers as sibling containers on the host's Docker daemon
         - /var/run/docker.sock:/var/run/docker.sock
         - infrachat-data:/app/data          # chat history, sessions, audit trail
         - ./.env:/app/.env                  # lets the GUI edit the configuration
         - ${HOME}/.ssh:/root/.ssh:ro        # SSH keys for the Linux MCP (optional)

     lldap:                                  # the user directory (light LDAP server)
       image: lldap/lldap:v0.6.4
       container_name: infrachat-lldap
       restart: unless-stopped
       environment:
         LLDAP_JWT_SECRET: ${LLDAP_JWT_SECRET:?set it in .env}
         LLDAP_KEY_SEED: ${LLDAP_KEY_SEED:?set it in .env}
         LLDAP_LDAP_BASE_DN: ${INFRACHAT_LDAP_BASE_DN:-dc=infrachat,dc=local}
         LLDAP_LDAP_USER_PASS: ${INFRACHAT_LDAP_BIND_PASSWORD:?set it in .env}
       volumes:
         - lldap-data:/data

     searxng:                                # private web search for the model (optional: Configuration › General › Internet)
       image: searxng/searxng:2026.11.29-254cb8159
       container_name: infrachat-searxng
       restart: unless-stopped
       environment:
         SEARXNG_SECRET: ${SEARXNG_SECRET:-change-me}
       volumes:
         - ./searxng/settings.yml:/etc/searxng/settings.yml:ro   # from the repository: enables the JSON format
       cap_drop: [ALL]
       cap_add: [CHOWN, SETGID, SETUID]

     redis:                                  # cache for routing decisions and the model list
       image: redis:7.4-alpine
       restart: unless-stopped
       command: ["redis-server", "--save", "", "--appendonly", "no", "--maxmemory", "64mb", "--maxmemory-policy", "allkeys-lru"]

   volumes:
     infrachat-data:
     lldap-data:
   ```

2. Create a minimal `.env` (everything can be changed later from the GUI):

   ```ini
   # Sign-in: three secrets, generate each with `openssl rand -hex 24`
   INFRACHAT_LDAP_BIND_PASSWORD=...
   LLDAP_JWT_SECRET=...
   LLDAP_KEY_SEED=...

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

4. Open <http://localhost:8765>, choose **Create account** and register: the first account is yours. See [Authentication and users](authentication.md).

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

Your `.env` and the `infrachat-data` volume (chat history) are kept. Each release is listed in the [Changelog](changelog.md), with upgrade notes when a release needs attention.

If you build the image yourself from a clone of the repository: `git pull && docker compose up -d --build`.

**Upgrading to 1.9.0:** the new [memory](memory.md) is on by default and, at the first start, reads the whole chat history in the background with the chat model. With a local model on CPU that can take hours and keeps Ollama busy (it pauses while someone chats). To pick a different model first, add `INFRACHAT_MEMORY=0` to `.env`, upgrade, choose the memory model in *Configuration › Models* (in 1.9.0: *Configuration › General*), then turn the memory on in *General*.

**Upgrading to 1.10.0:** to attach images, the model that reads them must see images. With Ollama install one, for example `ollama pull qwen3-vl:4b`, and *Configuration › Models › Images* picks it automatically. Text, PDF and Word attachments need nothing.

**Upgrading to 1.11.0:** the extractor now also finds recipes and documents, so at the first start every chat is read again once in the background (like the first start of 1.9.0). With a local model on CPU this takes a while; choose a faster memory model in *Configuration › Models* if needed.

## Next steps

Take the tour in the [User guide](user-guide.md).
