# Roadmap

Open work for InfraChat, grouped by theme. Priority: **P1** do next, **P2** soon, **P3** nice to have.
Effort: **S** (hours), **M** (about a day), **L** (several days).

## Security

| # | Item | Priority | Effort | Details |
| --- | --- | --- | --- | --- |
| S1 | Enforced approval for destructive tools | P1 | M | Today "ask for confirmation" is only an instruction in the system prompt, so a model can ignore it. Add a server-side gate: tools such as `vm_delete`, `node_reboot`, `node_shutdown`, `delete_path`, `rollback_snapshot`, `user_control` pause the turn and emit an `approval` event; the GUI shows Approve / Deny and the turn resumes. The tool list should be editable in Configuration. |
| S2 | Credentials visible in the process list | P1 | S | `start_proxmox` / `start_linux` pass secrets as `docker run -e NAME=value`, so they show up in `ps` and in `docker inspect`. Write them to a temporary `--env-file` with mode `0600` (deleted right after the container starts) or pass names only and set the values in the child's environment. |
| S3 | No authentication | P1 | M | Anyone who can reach the port can run commands on every configured host. Add optional authentication (shared token or basic auth first, OIDC later) enabled from Configuration, and refuse to bind to a non-loopback address without it unless explicitly overridden. |
| S4 | Docker socket mounted in the GUI container | P2 | L | `/var/run/docker.sock` gives the container control of the host daemon. Both MCP images already support `streamable-http` (`PROXMOX_MCP_TRANSPORT`, `UXMCP_TRANSPORT`, port 8080, path `/mcp`). Run them as separate compose services and add an HTTP MCP client, so the socket is no longer needed. Alternative: front the socket with a restricted proxy that only allows `docker run` of the two MCP images. |
| S5 | Audit log | P2 | M | Append-only log of every tool call (time, session, tool, arguments, result status, duration) with secrets masked, viewable in the GUI and exportable. |
| S6 | Container hardening | P2 | S | Run as a non-root user, read-only root filesystem where possible, drop capabilities, add `HEALTHCHECK`. |
| S7 | Secret masking in results | P3 | M | Mask passwords, tokens and private keys in tool results before they are stored in the chat history and sent back to the model. |

## Performance

| # | Item | Priority | Effort | Details |
| --- | --- | --- | --- | --- |
| P1 | Unbounded conversation history | P1 | M | Every round re-sends the whole history, including tool results of up to 20,000 characters each, so long chats overflow the context window and get slow and expensive. Trim or summarize old tool results, cap by estimated tokens, and keep the newest rounds intact. |
| P2 | Extra LLM call to route every message | P2 | S | `route_request` asks the LLM before each request. Use the keyword heuristic first and call the LLM only when it is ambiguous; optionally remember the domains per chat. |
| P3 | Tool calls run sequentially | P2 | S | The MCP client supports concurrent requests by id. Run the independent tool calls of one round in parallel (keep the order of the results). |
| P4 | Chat list parses every file | P2 | M | `/api/chats` reads and parses the full JSON (history and events) of every chat on each call. Keep a small index with id, title and updated time, and update it in `save_chat`. `save_chat` also rewrites the whole file each turn; consider append-only storage. |
| P5 | `/api/status` can be slow | P2 | S | It calls `list_models()` every time, and cloud providers have no timeout on `models.list()`. Cache the model list with a TTL, set a request timeout, and refresh in the background. |
| P6 | Context-size awareness per model | P3 | M | Read the context window of the selected model (Ollama `show`, provider metadata) and use it for the trimming in P1. |

## Missing features

| # | Item | Priority | Effort | Details |
| --- | --- | --- | --- | --- |
| F1 | Token streaming | P1 | M | The README promises streaming, but only events are streamed; the answer arrives whole. Stream the model output over SSE and render it incrementally. |
| F2 | Chat management | P2 | S | Rename, export (Markdown / JSON), search across chats, pin. The title is currently just the first line of the first message. |
| F3 | Tests and CI | P1 | M | There are no tests. Cover `config_store`, the MCP client (dead process, timeouts), the tool registry, the router and the API. Run them, plus the frontend build, in CI. |
| F4 | Reproducible builds | P2 | S | Commit `package-lock.json`, pin versions in `requirements.txt` (currently only `>=`), and pin the base images. |
| F5 | Structured logging | P2 | S | JSON logs with request and session ids, log level from Configuration. |
| F6 | Per-server permissions | P3 | M | Mark SSH servers read-only, or allow only a list of tools per server, enforced by the server rather than by the prompt. |
| F7 | MCP health view | P3 | S | Show last error, uptime and restart count per MCP in the Configuration page, and a manual "test" button that lists the tools. |
| F8 | Settings from the GUI for the remaining variables | P3 | S | `INFRACHAT_MCP_NETWORK`, `INFRACHAT_MCP_INIT_TIMEOUT` and the tool timeouts are still `.env`-only. |

## Recently completed

- Configurable limit on tool-call rounds per request (Configuration → General).
- Configuration page split into horizontal tabs.
- Copy-on-write tool registry; MCP restarts are swapped in atomically.
- The server starts even when no MCP is available, so the GUI can be used to fix the configuration.
- Dead MCP processes are detected immediately and restarted automatically on the next call.
- Stop interrupts slow LLM and tool calls.
- The router uses recent messages and the domains of recent tool calls to handle follow-ups.
- `.env` values containing a single quote are supported; the Linux MCP now receives its server variables unquoted.
- `INFRACHAT_ALLOWED_ORIGINS` for deployments behind a reverse proxy.
