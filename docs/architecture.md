# Architecture and API

## Components

```
Browser (Angular)  --HTTP/SSE-->  server.py (FastAPI)  ---->  mcp_agent.py (router + registry + MCP client)
                                        |                              |- Proxmox MCP   (docker run -i, JSON-RPC over stdio)
                                        |                              '- Linux SSH MCP (docker run -i, JSON-RPC over stdio)
                                        '---- LLM provider (Ollama / NVIDIA / any OpenAI-compatible API)
```

| File | Role |
| --- | --- |
| `server.py` | FastAPI application: chat endpoint (Server-Sent Events), provider/model selection, configuration API, chat history on disk, serves the built frontend. |
| `mcp_agent.py` | The agent core, usable on its own as a CLI: provider clients, the MCP stdio client, the tool registry, the router, the system prompt. |
| `config_store.py` | Reads and writes `.env` in place, preserving comments and order. |
| `frontend/` | The Angular single-page app (chat and configuration). |
| `VERSION` | The release version, the single source of truth. |

## One request, step by step

1. The browser POSTs the message to `/api/chat`. The server takes the **turn lock** (one request at a time) and opens an SSE stream.
2. The **router** decides which MCP domains are needed. It asks the LLM, using your last messages and the domains of recent tool calls as context, and falls back to a keyword heuristic.
3. Only the tools of those domains are given to the model, together with a system prompt that lists the available SSH servers.
4. The model answers. Text is **streamed** to the browser token by token. If the model calls tools, each call is executed on the MCP server and its result is added to the conversation; then the model is called again.
5. This repeats until the model answers without calling tools, or the **round limit** is reached.
6. The final answer and a summary (time, tokens) are sent, and the chat is saved to disk.

Slow model calls and tool calls run in helper threads, so **Stop** can abandon them immediately.

## The tool registry

`ToolRegistry` keeps, per domain, the running MCP client, its tools in OpenAI format and a routing table. Its dictionaries are **copy-on-write**: they are replaced, never modified, so the status endpoint and the agent loop always read a consistent snapshot while an MCP is being restarted. If a tool name exists in both MCPs, the second one is prefixed with its domain (`linux__name`). If an MCP process dies, the registry restarts it on the next call.

## Streaming events

`/api/chat` answers with `text/event-stream`. Each event has a name and a JSON payload:

| Event | Payload | Saved in history |
| --- | --- | --- |
| `user` | `{text}` | yes |
| `route` | `{domains}` | yes |
| `token` | `{text}`: a piece of the answer | no (transient) |
| `tool_call` | `{id, name, args}` | yes |
| `tool_result` | `{id, name, sec, result, error}` | yes |
| `llm` | `{sec, prompt, completion}`: token usage of one model call | no (transient) |
| `answer` | `{text}`: the final answer | yes |
| `done` | `{sec, in, out}` | yes |
| `stopped` | `{sec}` | yes |
| `error` | `{message}` | yes |

## HTTP API

All routes are under `/api`. Write requests need a matching `Origin` (see [Reverse proxy](reverse-proxy.md)).

| Method and path | Purpose |
| --- | --- |
| `GET /status` | Version, provider, model(s), MCPs and their tools, SSH servers |
| `POST /provider`, `POST /model` | Switch provider or model (refused while a request runs) |
| `POST /chat` | Send a message `{message, session}`; streams events |
| `POST /stop` | Stop the running request |
| `GET /chats`, `GET /chats/{id}`, `DELETE /chats/{id}` | Chat history |
| `GET /config` | Full configuration (secrets masked) |
| `PUT /config/ollama`, `PUT /config/proxmox`, `PUT /config/linux`, `PUT /config/settings` | Update a section |
| `POST /config/providers`, `PUT`/`DELETE /config/providers/{name}` | Manage LLM providers |
| `POST /config/servers`, `PUT`/`DELETE /config/servers/{n}` | Manage SSH servers |
| `POST /config/mcp/{domain}/restart` | Restart an MCP |

Configuration changes take the turn lock too, so they never happen in the middle of a request.

## Storage

- `.env`: configuration (edited in place; a backup of the previous version is written to the data directory).
- `data/chats/<id>.json`: one file per chat with its events and LLM history.

## The MCP servers

The two MCP servers are separate Docker images (`lordraw/proxmox-mcp`, `lordraw/linux-mcp`) that speak JSON-RPC over stdio. InfraChat starts them with `docker run --rm -i`, passes the credentials as environment variables and talks to them through a small client that matches responses to requests by id, detects a dead process at once, and restarts it when needed.
