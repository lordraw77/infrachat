# Configuration

Everything lives in a single `.env` file. You can edit it by hand, or from the **Configuration** page, which writes the same file (comments and ordering are preserved, and a backup is kept in the data volume as `env.bak`). Secrets are never shown in the GUI: leave a secret field empty to keep its current value.

> The page needs `.env` to be **writable**. With Docker, mount it read/write (`./.env:/app/.env`). If it is not, the page says so and becomes read-only.

The page has five tabs.

## General

![General settings](assets/screenshots/config-general.png)

| Setting | Meaning |
| --- | --- |
| **Max tool-call rounds per request** | A *round* is one model response that calls tools. When the limit is reached the request stops with an error. It protects you from models that loop. Default `20`, allowed `1`-`200`. Variable: `INFRACHAT_MAX_TOOL_ROUNDS`. |
| **Provider timeout** | How long to wait for the model provider before giving up, in seconds. For a streamed answer it is the longest silence between two pieces of text; for a plain request, the wait for the whole reply. Slow local models (CPU only, "thinking" models) may need more. Default `600` (10 minutes), allowed `10`-`86400`. Variable: `INFRACHAT_LLM_TIMEOUT`. Applies from the next request. |
| **Stream the model output** | Show the answer token by token. If a provider or model rejects streaming (some do, especially together with tools) InfraChat falls back to a normal request on its own. Turn it off to always use normal requests. Variable: `INFRACHAT_STREAMING` (`1`/`0`). |
| **Log detail** | What the container log shows. *Normal*: one line when each call to the model is sent (who asked, provider and model, messages, characters, tools, streamed or not) and one when it answers (seconds, finish reason, tokens, characters, tool calls) or fails, plus every tool run with its time and size. *Debug* also logs every API request (path and status, never the query string), the embedding calls, and a short preview of the last message, of the reply and of the tool arguments and results, with passwords, tokens and keys masked. Applies at once. Variable: `INFRACHAT_LOG_LEVEL` (`info`/`debug`). See [Reading the logs](troubleshooting.md#reading-the-logs). |
| **Route requests with keywords first** | Deciding whether a request needs the Proxmox or the Linux tools is done with a keyword heuristic first: instant, no model call. Only when no keyword matches does the model classify the request. Turn it off to **always** ask the model (one extra call per message, but it understands phrasing the keywords miss). Variable: `INFRACHAT_ROUTER_HEURISTIC` (`1`/`0`). |
| **Cache routing decisions and the model list** | Model routing answers are remembered and reused for the same request, and the model list is kept for 60 s. Shows the backend in use, entries, hits and misses, and a **Clear cache** button. Variable: `INFRACHAT_CACHE` (`1`/`0`). |
| **Cache lifetime** | Seconds an entry is kept (default 3600). Variable: `INFRACHAT_CACHE_TTL`. |
| **Redis URL** | Optional. Empty = in-memory cache (lost on restart). With `redis://[:password@]host:6379/0` the cache is shared and persistent; if Redis is unreachable InfraChat falls back to memory without failing. The password is masked in the GUI. Variable: `INFRACHAT_REDIS_URL`. |
| **Long-term memory** | Learn facts about the infrastructure from the conversations and give the relevant ones to the model. See [Memory](memory.md). Variable: `INFRACHAT_MEMORY` (`1`/`0`). |
| **Memory given to the model per request** | At most this many facts and characters of memory in each request (default `60` / `6000`). Raise for large infrastructures and big-context models. Variables: `INFRACHAT_MEMORY_FACTS` (`1`-`1000`), `INFRACHAT_MEMORY_CHARS` (`500`-`200000`). |
| **Conversation read per extraction call** | Long chats are read by the memory extractor in pieces of this many characters. Empty = automatic (`8000` with Ollama, `24000` otherwise). Variable: `INFRACHAT_MEMORY_CHUNK`. |
| **Internet for the model** | **Web search and reading pages** (`web_search`, `web_fetch`) through SearXNG — empty URL = the `searxng` service of `docker-compose.yml` — and **Software versions and end of life** (`software_versions`, from endoflife.date). Off by default: the search terms and the pages read leave your network. **Test the current settings** tries both. Variables: `INFRACHAT_WEB_SEARCH`, `INFRACHAT_SEARXNG_URL`, `INFRACHAT_SOFTWARE_VERSIONS` (`1`/`0`). See [the user guide](user-guide.md#looking-things-up-on-the-internet). |
| **Conversation sent to the model per call** | Above this many characters the output of tools run for earlier requests is cut to its beginning and end, then the oldest requests are left out; the saved chat is unchanged. Empty = automatic (`40000` with Ollama, `300000` otherwise). Variable: `INFRACHAT_HISTORY_CHARS`. |
| **Attached files: text given to the model per message** | Characters of attached files (logs, configs, PDF, Word) added to a message, shared among its files. Empty = automatic (`8000` with Ollama, `60000` otherwise). Variable: `INFRACHAT_ATTACH_CHARS`. |
| **Allowed origins (reverse proxy)** | Browser origins accepted in addition to the one matching the `Host` header. See [Reverse proxy](reverse-proxy.md). Variable: `INFRACHAT_ALLOWED_ORIGINS`. |

## Models

Which model does what, chosen from the list of models each provider offers.

| Card | What it does |
|---|---|
| **Chat** | Provider and model that answer the requests, the same choice as the sidebar. Applies at once to new messages; after a restart the chat starts again with the provider's default model (tab *LLM providers*). |
| **Images** | Provider and model that read the images attached to a message (the chat model only receives text). *Automatic*: the chat model when its name says it sees images, otherwise the first vision model installed in Ollama (`qwen3-vl`, `gemma3`, `llava`…), otherwise the chat model. Variables: `INFRACHAT_VISION_PROVIDER`, `INFRACHAT_VISION_MODEL`. |
| **Memory** | Provider and model that read the conversations and extract the facts for the [memory](memory.md); *same as the chat* by default. A local model keeps the text on your network but is slow on CPU; a cloud model is faster and more precise but receives the (masked) conversations. Variables: `INFRACHAT_MEMORY_PROVIDER`, `INFRACHAT_MEMORY_MODEL`. |

If a provider's list cannot be loaded, the model is typed by hand. In *LLM providers* the **Model** fields suggest the provider's models as you type.

## Authentication

Directory (LDAP) address and accounts, self-registration and session length. The settings are tested before they are saved. See [Authentication and users](authentication.md).

## MCP servers

![MCP servers](assets/screenshots/config-mcp.png)

The two tool servers, with their state (`active`, `stopped`, `unavailable`), tool count and Docker image. **Restart** stops and starts one. Expand *Variables and command* to see exactly which variables and `docker run` command are used. If an MCP failed to start, the error is shown here.

If an MCP process crashes, InfraChat notices immediately and restarts it the next time a tool is needed.

## LLM providers

![LLM providers](assets/screenshots/config-llm.png)

- **ollama**: the host (loopback or private network only, by design) and an optional default model.
- **Cloud providers** (OpenRouter, Groq, Gemini, Cerebras, Mistral, NVIDIA): paste an API key and optionally a model. A provider appears in the sidebar once it has a key. **Remove key** forgets it.
- **Add OpenAI-compatible provider**: any server that speaks the OpenAI chat API (LM Studio, vLLM, a corporate gateway...). Give it a name (2-20 characters, `a-z0-9`, starting with a letter), a base URL such as `https://host/v1`, a key (use any value if the server does not check it) and a model.

## Proxmox

![Proxmox settings](assets/screenshots/config-proxmox.png)

Host, port (default `8006`), user, password or **token ID + token secret**, SSL verification and the MCP image. **Save and restart MCP** applies the change immediately.

## SSH servers

The list of Linux servers (host, port, user, VMID, tags) moved here from the sidebar; use `sort` to order it by name and the **search** box to find a server by name, host, user, tag or VMID. **Edit** opens the server in a modal dialog; the form below the list adds a new one.

![SSH servers](assets/screenshots/config-ssh.png)

One card per Linux host. A server needs a host and a user, plus a password or an SSH key path (inside the container, for example `/root/.ssh/id_ed25519`). Optional fields:

- **Sudo password**, if `sudo` needs one.
- **VMID (Proxmox)**: ties the host to a Proxmox guest so the agent can reason about both.
- **Tags**: free labels separated by `,` or `;`.

Saving restarts the Linux MCP. The image used for it can be changed at the bottom of the tab.

## Environment variables

Defaults are in parentheses.

### Proxmox MCP

| Variable | Description |
| --- | --- |
| `PROXMOX_MCP_HOST` | Proxmox host name or address |
| `PROXMOX_MCP_PORT` | API port (`8006`) |
| `PROXMOX_MCP_USER` | User, e.g. `root@pam` |
| `PROXMOX_MCP_PASSWORD` | Password (or use a token) |
| `PROXMOX_MCP_TOKEN_ID`, `PROXMOX_MCP_TOKEN_SECRET` | API token |
| `PROXMOX_MCP_VERIFY_SSL` | `true` / `false` |
| `PROXMOX_MCP_DOCKER_IMAGE` | MCP image (`lordraw/proxmox-mcp:latest`) |

### Linux SSH MCP

| Variable | Description |
| --- | --- |
| `UXMCP_SERVER_<n>_LABEL`, `_HOST`, `_PORT`, `_USER` | Server `n` (numbering must be contiguous: it stops at the first missing `HOST`) |
| `UXMCP_SERVER_<n>_PASSWORD`, `_KEY_PATH`, `_SUDO_PASSWORD` | Credentials |
| `UXMCP_SERVER_<n>_VMID`, `_TAGS` | Proxmox VMID and tags |
| `UXMCP_MCP_DOCKER_IMAGE` | MCP image (`lordraw/linux-mcp:latest`) |
| `UXMCP_MCP_SSH_KEY_DIR` | Host directory mounted at `/root/.ssh` in the MCP (`~/.ssh`) |

### LLM providers

| Variable | Description |
| --- | --- |
| `PROXMOX_MCP_OLLAMA_HOST` (or `UXMCP_MCP_OLLAMA_HOST`) | Ollama endpoint, loopback or private network only (`http://localhost:11434`) |
| `OLLAMA_MODEL` | Default Ollama model (`llama3.2:1b`) |
| `<PROVIDER>_API_KEY` | API key, e.g. `NVIDIA_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `CEREBRAS_API_KEY`, `MISTRAL_API_KEY` |
| `<PROVIDER>_MODEL` | Model for that provider |
| `INFRACHAT_PROVIDER_<NAME>_BASE_URL`, `..._DEFAULT_MODEL` | A custom OpenAI-compatible provider |

### InfraChat runtime

| Variable | Description |
| --- | --- |
| `INFRACHAT_PROVIDER` | Provider at startup (`ollama`) |
| `INFRACHAT_HOST`, `INFRACHAT_PORT` | Bind address and port (`127.0.0.1`, `8765`; the Docker image uses `0.0.0.0`) |
| `INFRACHAT_PUBLISH_PORT` | Host port published by the compose file (`8765`) |
| `INFRACHAT_DATA` | Directory for chat history (`./data`) |
| `INFRACHAT_ENV_FILE` | Path of the file the GUI edits (`./.env`) |
| `INFRACHAT_STATIC` | Directory with the built frontend |
| `INFRACHAT_MAX_TOOL_ROUNDS` | Tool-call rounds per request (`20`) |
| `INFRACHAT_LDAP_URL`, `INFRACHAT_LDAP_BASE_DN`, `INFRACHAT_LDAP_USERS_DN`, `INFRACHAT_LDAP_BIND_DN`, `INFRACHAT_LDAP_BIND_PASSWORD`, `INFRACHAT_LDAP_FLAVOR`, `INFRACHAT_LLDAP_URL` | Directory used for sign-in, see [Authentication](authentication.md) |
| `INFRACHAT_AUTH` | `off` turns sign-in off even when an LDAP URL is set |
| `INFRACHAT_ALLOW_REGISTRATION`, `INFRACHAT_SESSION_MINUTES` | Self-registration (`1`/`0`) and session length in minutes (`720`) |
| `INFRACHAT_TRUST_PROXY`, `INFRACHAT_COOKIE_SECURE` | Use `X-Forwarded-For/Proto` from a reverse proxy; always mark the cookie `Secure` |
| `LLDAP_JWT_SECRET`, `LLDAP_KEY_SEED` | Secrets of the bundled lldap server |
| `INFRACHAT_LLM_TIMEOUT` | Provider timeout in seconds (`600`) |
| `INFRACHAT_STREAMING` | `1` to stream tokens, `0` to disable (`1`) |
| `INFRACHAT_LOG_LEVEL` | Log detail: `info` or `debug` (`info`) |
| `INFRACHAT_ROUTER_HEURISTIC` | `1` keyword routing first, `0` always ask the model (`1`) |
| `INFRACHAT_CACHE` | `1` to enable the cache, `0` to disable (`1`) |
| `INFRACHAT_CACHE_TTL` | Cache lifetime in seconds (`3600`) |
| `INFRACHAT_REDIS_URL` | Redis URL for a shared cache; empty = in memory |
| `INFRACHAT_ALLOWED_ORIGINS` | Extra accepted browser origins, comma-separated |
| `INFRACHAT_MEMORY` | `1` long-term memory on, `0` off (`1`) |
| `INFRACHAT_MEMORY_PROVIDER`, `INFRACHAT_MEMORY_MODEL` | Provider and model that extract facts (default: the chat ones) |
| `INFRACHAT_VISION_PROVIDER`, `INFRACHAT_VISION_MODEL` | Model that reads attached images (empty = automatic, see *Models*) |
| `INFRACHAT_ATTACH_CHARS` | Characters of attached files given to the model per message (`8000` with Ollama, `60000` otherwise) |
| `INFRACHAT_WEB_SEARCH` | `1` gives the model `web_search` and `web_fetch` (`0`) |
| `INFRACHAT_SEARXNG_URL` | SearXNG used by `web_search` (`http://searxng:8080`, the service of `docker-compose.yml`) |
| `INFRACHAT_WEB_PROXY` | Proxy used only by `web_fetch` and `software_versions` (empty: `HTTP(S)_PROXY` of the environment, or direct) |
| `INFRACHAT_WEB_CA_BUNDLE` | CA bundle for those requests, e.g. the host's bundle mounted in the container, with the CA of a TLS-inspecting proxy |
| `INFRACHAT_SOFTWARE_VERSIONS` | `1` gives the model `software_versions` (endoflife.date) (`0`) |
| `SEARXNG_SECRET` | Secret key of the bundled SearXNG (set a long random string) |
| `INFRACHAT_HISTORY_CHARS` | Characters of conversation sent to the chat model per call (`40000` with Ollama, `300000` otherwise) |
| `INFRACHAT_MEMORY_EMBED_MODEL` | Embedding model on the memory provider that matches recipes and documents by meaning (empty = words only; also in *Models*) |
| `INFRACHAT_MEMORY_EMBED_MIN` | Similarity (0-1) above which a recipe or document matches (`0.6`) |
| `INFRACHAT_MEMORY_STALE_DAYS` | Days after which an unconfirmed fact is shown as possibly outdated (`180`) |
| `INFRACHAT_MEMORY_CHUNK` | Characters of conversation per extraction call (`8000` with Ollama, whose default context is 4096 tokens; `24000` otherwise) |
| `INFRACHAT_MCP_NETWORK` | Docker network for the MCP containers, e.g. `host` if the bridge NAT does not work |
| `INFRACHAT_MCP_INIT_TIMEOUT` | Seconds to wait for an MCP to start, including the image pull (`300`) |

### Quoting rules for `.env`

Values with spaces, `#` or quotes are quoted automatically when saved from the GUI. One combination is **not supported**: a dollar sign (`$`) together with a single quote (`'`) or a backslash (`\`), because the tools that read `.env` (Docker Compose and python-dotenv) disagree on how to escape `$` inside double quotes. Choose a different value for such a password.

## Redis cache

The bundled `docker-compose.yml` starts a small `redis` service (`redis:7.4-alpine`, 64 MB, no persistence, not published on the host) and points InfraChat to it with `INFRACHAT_REDIS_URL=redis://redis:6379/0`. You can change or clear the URL in *Configuration > General*; with an empty URL, or if Redis is unreachable, the cache works in memory. Only routing decisions and the model list are cached; tool results never are, because infrastructure state changes.

If you run the image on its own (`docker run lordraw/infrachat`), there is no Redis and the cache is in memory unless you set the URL.

## My preferences

Settings of the signed-in user (without authentication, shared by everyone using the instance):

| Setting | What it does |
| --- | --- |
| **Mode of new requests** | **📋 plan** (analysis and a report, nothing changed), **⚡ auto** (everything runs without asking), **✋ ask** (every command waits for approval). Also chosen next to *Send* for each request; the last one is remembered. See [the user guide](user-guide.md#plan-auto-and-ask). |
| **Ask me to approve destructive actions** | Deleting, stopping, rebooting, rolling back, removing packages or users, firewall and network changes wait for ✓ Approve / ✗ Deny, in auto mode too. On by default. |
| **Browser notification when a request ends** | A notification when a request finishes, fails, is stopped or waits for an approval while the page is not in view. Shows the browser permission, with *Allow notifications* and *Send a test*. On by default. |

## Internet behind a corporate proxy

The internet tools make two kinds of requests, configured separately:

- **SearXNG** (`web_search`) goes out to the search engines with its own settings: set the proxy in `searxng/settings.yml` under `outgoing.proxies` (environment variables are not used for this), and the CA with `outgoing.verify` or `SSL_CERT_FILE`.

  ```yaml
  outgoing:
    proxies:
      all://:
        - http://proxy.example.com:8080
  ```

- **InfraChat** (`web_fetch`, `software_versions`) uses *Proxy for the internet tools* and *CA bundle* (`INFRACHAT_WEB_PROXY`, `INFRACHAT_WEB_CA_BUNDLE`). They apply only to those two tools: Ollama, Proxmox and the SSH servers never go through them. Prefer them to setting `HTTP_PROXY` / `HTTPS_PROXY` on the whole container: with those, every `http://` request (for example to Ollama) goes to the proxy, and `NO_PROXY` does not accept networks such as `10.0.0.0/8`, only names and single addresses.

With `network_mode: host` the service name `searxng` cannot be resolved: publish SearXNG on `127.0.0.1` and set the SearXNG URL to it (for example `http://127.0.0.1:8888`). **Test the current settings** shows whether the search works and whether endoflife.date is reached, and through which proxy.
