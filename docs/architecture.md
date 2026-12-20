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
| `memory.py` | The long-term [memory](memory.md): facts and entities (graph), recipes, documents, the background extractor and the memory tools of the chat model. |
| `prompts.py` | The [prompt library](prompts.md): the `[variable]` parser (required / optional, types, defaults), validation, rendering, 🪄 make generic (concrete values to variables, without the model), the generator's request to the model and the example prompts. |
| `hosts.py` | Per-host history from the audit trail: the hosts each tool call acted on, change detection, the `host_history` tool. |
| `llmlog.py` | Wraps every provider client made by `build_client`: one log line per model call sent and one per reply (or error), with caller, model, size, time, tokens and tool calls; at `INFRACHAT_LOG_LEVEL=debug` also masked previews and the embedding calls. |
| `web.py` | Internet for the model: `web_search` (SearXNG), `web_fetch` (public pages as text, local network refused), `software_versions` (endoflife.date). |
| `reports.py` | Incident / change report of a chat: the request to the model and the tool-call timeline. |
| `attachments.py` | Files and images attached to a message: text extraction (text, PDF, Word) and image reading with a vision model. |
| `config_store.py` | Reads and writes `.env` in place, preserving comments and order. |
| `frontend/` | The Angular single-page app (chat and configuration). |
| `VERSION` | The release version, the single source of truth. |

## One request, step by step

1. The browser POSTs the message to `/api/chat`. The server takes the **turn lock** (one request at a time) and opens an SSE stream.
2. The **router** decides which MCP domains are needed. It asks the LLM, using your last messages and the domains of recent tool calls as context, and falls back to a keyword heuristic.
3. Only the tools of those domains are given to the model, together with a system prompt that lists the available SSH servers and the relevant part of the [memory](memory.md): facts about the hosts named in the request, the recipes and documents that match it, and the memory tools.
   Attached files are read first: their text (and what a vision model sees in the images) is added to the message.
4. The model answers. Text is **streamed** to the browser token by token. If the model calls tools, each call is executed on the MCP server and its result is added to the conversation; then the model is called again.
5. This repeats until the model answers without calling tools, or the **round limit** is reached.
6. The final answer and a summary (time, tokens) are sent, and the chat is saved to disk.

Slow model calls and tool calls run in helper threads, so **Stop** can abandon them immediately.

## The tool registry

`ToolRegistry` keeps, per domain, the running MCP client, its tools in OpenAI format and a routing table. Its dictionaries are **copy-on-write**: they are replaced, never modified, so the status endpoint and the agent loop always read a consistent snapshot while an MCP is being restarted. If a tool name exists in both MCPs, the second one is prefixed with its domain (`linux__name`). If an MCP process dies, the registry restarts it on the next call.

The memory tools (`memory_search`, `memory_save`, `memory_forget`, `memory_rescan`, `recipe_find`, `recipe_save`, `document_get`, `document_save`) are not MCP tools: the server answers them itself, from `data/memory.db`.

Every exposed tool gets an extra required argument, `purpose`: one sentence in which the model says what the call is for. The registry strips it before the call reaches the MCP server; the UI shows it as the title of the step.

## Streaming events

`/api/chat` answers with `text/event-stream`. Each event has a name and a JSON payload:

| Event | Payload | Saved in history |
| --- | --- | --- |
| `user` | `{text, files?}`: `files` are the attachments `{id, name, mime, size, kind}` | yes |
| `attachment` | `{id, name, kind, sec, chars?, model?, truncated?, error?}`: one attached file read | yes |
| `route` | `{domains}` | yes |
| `token` | `{text}`: a piece of the answer | no (transient) |
| `memory` | `{facts, available, items, recipes, documents}`: the facts given to the model (and how many were relevant), the recipes and documents offered | yes |
| `tool_call` | `{id, name, args, purpose}`: `purpose` is what the call is for (see below) | yes |
| `tool_result` | `{id, name, sec, result, error}` | yes |
| `llm` | `{sec, prompt, completion}`: token usage of one model call | no (transient) |
| `answer` | `{text}`: the final answer | yes |
| `done` | `{sec, in, out}` | yes |
| `stopped` | `{sec}` | yes |
| `error` | `{message}` | yes |

## Requests outlive the browser

Each chat request is a `Turn` on the server: a worker thread publishes its events to every reader. The browser that sent it is just one reader. If it navigates away, reloads or closes, the request carries on and is saved when it ends; a browser that comes back re-attaches with `GET /chats/{id}/attach`, which first sends everything that happened so far (including the text streamed up to that moment) and then the live events.

## HTTP API

All routes are under `/api`. Write requests need a matching `Origin` (see [Reverse proxy](reverse-proxy.md)). With authentication on, every route except `/auth/config`, `/auth/login` and `/auth/register` needs the session cookie and answers `401` without it.

| Method and path | Purpose |
| --- | --- |
| `GET /status` | Version, provider, model(s), MCPs and their tools, SSH servers |
| `POST /provider`, `POST /model` | Switch provider or model (refused while a request runs) |
| `GET /models?provider=` | Models offered by any configured provider (cached 60 s), for the pickers in *Configuration › Models* |
| `POST /chat` | Send a message `{message, session, attachments?: [{name, type, data (base64)}]}`; streams events |
| `GET /chats/{id}/files/{file}` | A file attached to the chat (images inline, other files as a download) |
| `POST /stop` | Stop your running request `{session}` |
| `GET /auth/config`, `GET /auth/me`, `POST /auth/login`, `POST /auth/logout`, `POST /auth/register` | Sign-in state and session |
| `PUT /auth/profile`, `POST /auth/password` | Your profile and password |
| `GET`/`POST /users`, `PUT`/`DELETE /users/{name}`, `POST /users/{name}/password` | User management |
| `GET /audit`, `GET /audit/facets`, `GET /audit/export` | Audit trail (filters: `q user category action status chat ip since until`) |
| `PUT /config/auth`, `POST /config/auth/test` | Directory settings |
| `GET /chats`, `GET /chats/{id}`, `DELETE /chats/{id}` | Chat history (running chats are flagged `running`). `GET /chats?q=text` keeps the chats whose title, questions or answers contain `text` (case-insensitive) and adds a `snippet` around the match |
| `GET /chats/{id}/attach` | Re-join a running request: a `snapshot` event with what already happened, then the live events |
| `GET /config` | Full configuration (secrets masked) |
| `PUT /config/ollama`, `PUT /config/proxmox`, `PUT /config/linux`, `PUT /config/settings` | Update a section |
| `POST /config/providers`, `PUT`/`DELETE /config/providers/{name}` | Manage LLM providers |
| `POST /config/servers`, `PUT`/`DELETE /config/servers/{n}` | Manage SSH servers |
| `POST /config/mcp/{domain}/restart` | Restart an MCP |
| `GET /memory`, `GET /memory/graph`, `GET /memory/status` | [Memory](memory.md): entities with their facts (filters `q kind scope`), the graph, the extraction status |
| `POST /memory/facts`, `PUT`/`DELETE /memory/facts/{id}` | Add, edit (also `private`), delete a fact |
| `PUT`/`DELETE /memory/entities/{id}` | Rename an entity, change kind or aliases, delete it with its facts |
| `POST /memory/rescan` | Read the history again: `{all: false}` the new messages, `{all: true}` everything |
| `GET`/`POST /memory/recipes`, `PUT`/`DELETE /memory/recipes/{id}` | [Recipes](memory.md#recipes): list (filter `q`), add, edit (also `private`), delete |
| `GET`/`POST /memory/documents`, `GET`/`PUT`/`DELETE /memory/documents/{id}` | [Documents](memory.md#documents): list, content (`?download=1` as a file), add, edit, delete |
| `GET /memory/export`, `POST /memory/import` | Download the memory as JSON (shared facts, the caller's private ones, entities, chats read); merge such a file |
| `GET`/`POST /prompts`, `GET`/`PUT`/`DELETE /prompts/{id}` | [Prompt library](prompts.md): list (filter `q`, every word must match; most used first), get one with its `variables`, add, edit (also `private`, `variables: [{name, label, help}]`), delete. The variables are extracted from the text on every save |
| `POST /prompts/parse` | `{text}` → `{variables, errors, warnings}` (errors and warnings with their `line`): the editor's live view and the check of a message typed in the chat |
| `POST /prompts/render` | `{id, values}` (a saved prompt, counted as a use) or `{text, values}` → `{text, mode}`; missing or invalid values: `422` with `fields: {name: problem}` |
| `GET /prompts/choices` | What `@server` and `@vm` variables offer: the SSH servers and the VMs / containers known to the memory |
| `POST /prompts/generate` | `{goal}` or `{message}` → a prompt written by the chat model (not saved), with its `variables` and remaining `errors`. With `stream: true` the answer is NDJSON (`application/x-ndjson`), one event per line: `start` (provider, model), `step` (what is happening), `token` (text written by the model), then `done` (`data` = the result) or `error`; closing the connection stops the model call |
| `POST /prompts/generalize` | 🪄 Make generic, without the model: `{text, overrides: {id: {use, name, default}}, extra: [values]}` → `{text, candidates: [{id, name, value, type, kind, line, count, use, default, can_default, required, secret, note}], variables, errors, warnings}`; a password is masked in `value`; the `id` is stable for the same value. Nothing is stored or audited |
| `POST /prompts/examples` | Add the example prompts not in the library yet (shared) |
| `GET /prompts/export`, `POST /prompts/import` | Download the prompts you can see as JSON; add the prompts of such a file (`{added, skipped: [{name, reason}]}`) |

Chat requests of different users run concurrently (one per chat). A configuration change needs the agent idle: it is refused with `409` while any request runs, and new requests are refused while it is applied.

## Storage

- `.env`: configuration (edited in place; a backup of the previous version is written to the data directory).
- `data/chats/<id>.json`: one file per chat with its owner, events and LLM history.
- `data/memory.db` (SQLite): the [memory](memory.md) (entities, facts, recipes, documents, which chats have been read and by which extractor version).
- `data/uploads/<chat>/`: the files attached to the messages of a chat (deleted with the chat).
- `data/infrachat.db` (SQLite): login sessions (token hashes), per-user preferences, the [prompt library](prompts.md) and the append-only [audit trail](audit.md).
- The user accounts are not stored by InfraChat: they are in the LDAP directory (`lldap-data` volume for the bundled lldap).

## The MCP servers

The two MCP servers are separate Docker images (`lordraw/proxmox-mcp`, `lordraw/linux-mcp`) that speak JSON-RPC over stdio. InfraChat starts them with `docker run --rm -i`, passes the credentials as environment variables and talks to them through a small client that matches responses to requests by id, detects a dead process at once, and restarts it when needed.
