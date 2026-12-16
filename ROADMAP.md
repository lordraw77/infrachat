# Roadmap

Open work for InfraChat, grouped by theme. Priority: **P1** do next, **P2** soon, **P3** nice to have.
Effort: **S** (hours), **M** (about a day), **L** (several days).

## Security

| # | Item | Priority | Effort | Details |
| --- | --- | --- | --- | --- |
| S2 | Credentials visible in the process list | P1 | S | `start_proxmox` / `start_linux` pass secrets as `docker run -e NAME=value`, so they show up in `ps` and in `docker inspect`. Write them to a temporary `--env-file` with mode `0600` (deleted right after the container starts) or pass names only and set the values in the child's environment. |
| S8 | Authentication hardening | P2 | M | Add two-factor sign-in (TOTP) and OIDC/SSO, an account lock-out list, roles (read-only users, who may use destructive tools), password-change notification, and audit retention / export to syslog or an external SIEM. |
| S4 | Docker socket mounted in the GUI container | P2 | L | `/var/run/docker.sock` gives the container control of the host daemon. Both MCP images already support `streamable-http` (`PROXMOX_MCP_TRANSPORT`, `UXMCP_TRANSPORT`, port 8080, path `/mcp`). Run them as separate compose services and add an HTTP MCP client, so the socket is no longer needed. Alternative: front the socket with a restricted proxy that only allows `docker run` of the two MCP images. |
| S6 | Container hardening | P2 | S | Run as a non-root user, read-only root filesystem where possible, drop capabilities, add `HEALTHCHECK`. |
| S7 | Secret masking in results | P3 | M | Mask passwords, tokens and private keys in tool results before they are stored in the chat history and sent back to the model. |

## Performance

| # | Item | Priority | Effort | Details |
| --- | --- | --- | --- | --- |
| P3 | Tool calls run sequentially | P2 | S | The MCP client supports concurrent requests by id. Run the independent tool calls of one round in parallel (keep the order of the results). |
| P4 | Chat list parses every file | P2 | M | `/api/chats` reads and parses the full JSON (history and events) of every chat on each call, and the new search does it for the text of every chat. Keep a small index with id, title and updated time, and update it in `save_chat`. `save_chat` also rewrites the whole file each turn; consider append-only storage. |
| P6 | Context-size awareness per model | P3 | M | Read the context window of the selected model (Ollama `show`, provider metadata) and use it as the default conversation size (`INFRACHAT_HISTORY_CHARS`, trimming added in 1.12.0). |

## Missing features

| # | Item | Priority | Effort | Details |
| --- | --- | --- | --- | --- |
| F2 | Chat management | P2 | S | Rename, export to a file (JSON), pin. The title is currently just the first line of the first message. Search and copy as markdown are done (1.7.0). |
| F4 | Reproducible builds | P2 | S | `package-lock.json` is now committed. Still to do: pin versions in `requirements.txt` (currently only `>=`) and pin the base images. |
| F5 | Structured logging | P2 | S | JSON logs with request and session ids, log level from Configuration. |
| F6 | Per-server permissions | P3 | M | Mark SSH servers read-only, or allow only a list of tools per server, enforced by the server rather than by the prompt. |
| F7 | MCP health view | P3 | S | Show last error, uptime and restart count per MCP in the Configuration page, and a manual "test" button that lists the tools. |
| F8 | Settings from the GUI for the remaining variables | P3 | S | `INFRACHAT_MCP_NETWORK`, `INFRACHAT_MCP_INIT_TIMEOUT` and the tool timeouts are still `.env`-only. |

## Recently completed

- **1.14.1:** proxy and CA bundle dedicated to the internet tools; the internet test explains why a search found nothing.
- **1.14.0:** internet for the model: web search through a bundled SearXNG, page reading, software versions and end of life (endoflife.date).
- **1.13.1:** quieter plan / auto / ask selector; clear button in the search boxes.
- **1.13.0:** chat modes plan / auto / ask, server-side approval of destructive actions (S1), browser notifications, per-user preferences.
- **1.12.2:** Hosts page redesigned; search in the SSH servers.
- **1.12.1:** SSH servers are edited in a modal dialog.
- **1.12.0:** long conversations trimmed to the model's context (P1), 🖥 Hosts page (what was done on each server), recipes run on several servers, incident reports from a chat; general facts by topic, why each memory item was given, 👎 wrong facts, Memory › Cleanup, possibly outdated facts, optional similarity model for recipes and documents.
- **1.11.1:** the memory given to the model follows the host named in the newest message; only matching recipes and documents are offered.
- **1.11.0:** recipes (reusable configuration procedures written and replayed by the model) and documents (e.g. a proxy's CA) in the memory; the history is read again when the extractor learns something new.
- **1.10.0:** files and images in the chat (text, PDF, Word, screenshots read by a vision model); Models tab; memory export/import, a navigable graph, configurable memory size, the facts used shown in the chat.
- **1.9.0:** long-term memory of infrastructure facts learned from the chats (history included), shared or private, with a graph view.
- **1.8.0:** every tool call shows what it is for; senior SRE system prompt.
- **1.7.0:** search in the chat history; copy an answer or the whole chat as markdown.
- **1.6.1:** session length configured in minutes.
- **1.6.0:** configurable provider timeout; the session cookie slides with the session.
- **1.5.0:** requests that keep running when you leave the page and resume on return; SSH servers list moved to the configuration.
- **1.4.0:** multi-user with LDAP sign-in (bundled lldap), self-registration, user management and profile/password pages, per-user chats, concurrent chats, and a detailed append-only audit trail.
- **1.3.0:** conversation navigation rail and a chat view that no longer jumps while you read.
- **1.2.0:** keyword routing first with a setting to always ask the model, and a cache (memory or Redis) for routing decisions and the model list.
- **1.1.1:** fixed a page freeze while streaming an incomplete table row; diagnostic log lines and browser timings.
- **1.1.0:** token streaming (with automatic fallback and a setting to turn it off), a pytest suite and GitHub Actions CI, multi-architecture (`amd64`, `arm64`) image published to Docker Hub on every release with a refreshed overview, GitHub Releases, a documentation site (GitHub Pages) and wiki generated from `docs/`, a user guide with screenshots, demo server and screenshot generator, `package-lock.json`, a reverse-proxy guide.
- **1.0.0:** see below.

- Configurable limit on tool-call rounds per request (Configuration → General).
- Configuration page split into horizontal tabs.
- Copy-on-write tool registry; MCP restarts are swapped in atomically.
- The server starts even when no MCP is available, so the GUI can be used to fix the configuration.
- Dead MCP processes are detected immediately and restarted automatically on the next call.
- Stop interrupts slow LLM and tool calls.
- The router uses recent messages and the domains of recent tool calls to handle follow-ups.
- `.env` values containing a single quote are supported; the Linux MCP now receives its server variables unquoted.
- `INFRACHAT_ALLOWED_ORIGINS` for deployments behind a reverse proxy.
