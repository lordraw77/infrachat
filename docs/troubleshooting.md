# Troubleshooting

## The configuration page says `.env` is not writable

The container cannot write the file. Mount it read/write: `./.env:/app/.env` (not `:ro`) and make sure the file exists and is writable by the container user. A single-file bind mount is edited **in place** by InfraChat, so atomic replacement by other tools (some editors) may leave the container with a stale view: restart the container after editing by hand.

## An MCP shows `unavailable` or `stopped`

Open *Configuration > MCP servers*: the error is shown on the card. Common causes:

| Message | Cause and fix |
| --- | --- |
| `failed to connect to the docker API at unix:///var/run/docker.sock` | The Docker socket is not mounted, or the user cannot access it. Add `- /var/run/docker.sock:/var/run/docker.sock`. |
| `No such file or directory: 'docker'` | InfraChat runs outside the official image and the Docker CLI is not installed. |
| `timeout on 'initialize'` | The MCP image is still being pulled, or the network is slow. Increase `INFRACHAT_MCP_INIT_TIMEOUT` (default 300 s) or pull the image once by hand. |
| `PROXMOX_MCP_HOST is not set` | Fill in the Proxmox host and click **Save and restart MCP**. |
| `MCP process is not running (last output: ...)` | The container exited. The text after `last output` is its last error line. |

After fixing the cause press **Restart**. A crashed MCP is also restarted automatically the next time a tool is called.

If the Docker bridge network cannot reach your LAN (NAT problems), set `INFRACHAT_MCP_NETWORK=host`.

## `origin not allowed` when sending a message or saving

A reverse proxy is rewriting the `Host` header. See [Reverse proxy](reverse-proxy.md).

## "No MCP server is running"

Both MCPs failed to start. The server stays up so you can fix the configuration; see the first table above.

## The model ignores its instructions or "forgets" the context (Ollama)

The OpenAI-compatible endpoint of Ollama does not let InfraChat set the context size, so the default (a few thousand tokens, depending on the Ollama version) applies. When a long conversation exceeds it, Ollama may silently drop the **beginning**, which includes the instructions. Symptoms: the model stops using tools or gives odd answers in long chats. Start a new conversation, use a model configured with a larger context, or raise the default in Ollama's settings (`OLLAMA_CONTEXT_LENGTH` in recent versions).

## Tool calls fail or loop with a small model

Small models (1-3B parameters) often produce malformed tool calls. Use a larger model (7-8B or more). The **tool-call round limit** stops a loop after 20 rounds by default.

## "Request timed out" from the model

A slow model (a local model on CPU, a large "thinking" model) can take longer than the provider timeout. Raise **Provider timeout** in *Configuration > General* (default 600 seconds; for streamed answers it is the silence allowed between two pieces of text). InfraChat retries a failed provider call once.

## Streaming looks broken

Some local models or older servers cannot stream tool calls. InfraChat falls back to a normal request when the server rejects streaming, but if a provider returns garbage while streaming, turn **Stream the model output** off in *Configuration > General*. If the answer freezes while it is being written, update to 1.1.1 or later (a half-written table used to hang the page). Behind a proxy, make sure responses are not buffered ([Reverse proxy](reverse-proxy.md)).

## A password with a quote is rejected

A value that contains a `$` together with a `'` or a backslash cannot be stored safely in `.env` (see [Configuration](configuration.md#quoting-rules-for-env)). Change the password or avoid one of those characters.

## Stop did not stop the operation

Stop abandons the wait immediately, but a tool that already started on a host (a long command, a backup) may keep running there. Check the host, or the Proxmox task list.

## I cannot sign in

- *wrong username or password*: usernames are lower case; five failures lock the address out for five minutes (the sign-in page says so).
- *directory unavailable* or *rejected the service account*: InfraChat cannot reach the LDAP server, or `INFRACHAT_LDAP_BIND_PASSWORD` does not match the directory admin password. Check `docker compose logs lldap`, and see [If you are locked out](authentication.md#if-you-are-locked-out).
- `docker compose up` stops with *set LLDAP_JWT_SECRET in .env*: add the three secrets of the [first start](authentication.md#first-start).
- You are sent back to the sign-in page often: the session expired (12 hours without activity by default), or it was closed because the password changed.

## Reading the logs

InfraChat prints timestamped diagnostic lines (`docker compose logs -f infrachat`):

```
10:13:40 [infrachat] chat: request received (chat 3f2a, streaming=on)
10:13:40 [infrachat] turn: routed to ['proxmox']
10:13:40 [infrachat] llm → chat_completion · ollama/qwen3:14b · 6 messages, 18.2k chars, 42 tools, streamed
10:13:41 [infrachat] llm   chat_completion · first text after 1.0s
10:13:41 [infrachat] llm ← chat_completion · 1.1s · finish tool_calls · 5210 in / 31 out tokens · 0 chars of text · tool calls: list_vms
10:13:41 [infrachat] tool: list_vms called — list the VMs of the cluster
10:13:41 [infrachat] tool: list_vms finished in 0.1s, 2.4k chars
10:13:42 [infrachat] llm: first token after 1.2s
10:13:49 [infrachat] llm: stream done in 8.9s — 127 chunks, 116 text deltas, 0 tool calls
10:13:49 [infrachat] chat: stream closed (116 token events sent to the client)
```

- Every call to a model provider has a `llm →` line when it is sent and a `llm ←` line when it answers (or `llm ✗` with the error): the name after the arrow says who asked (`chat_completion` for the chat, `_route_request` for the router, `prompts_generate` for ✨ Generate, the memory extractor, the report…), then the time, the finish reason (`length` = the answer was cut by the model's limit) and the tokens.
- A ✨ Generate or ✨ turn values into variables that seems stuck: look for the `prompt generate:` lines (each try, *the reply is not a template*, *syntax errors*, *done*), and for an `llm →` without its `llm ←` (the model is still working).
- **More detail**: set *Log detail* to *debug* (Configuration → General, or `INFRACHAT_LOG_LEVEL=debug`): every API request with its status and time, the embedding calls, and a short preview of the last message, of each reply, of the tool arguments and of the tool results, with secrets masked. It applies at once; set it back to *normal* afterwards.
- A long gap before `routed to` is the routing call; before `first token` it is the model itself (a slow or CPU-only local model).
- `no text deltas` means the model answered without streaming text; `falling back` means the server rejected streaming.
- The browser console (F12) also prints `[infrachat] first token at +…s` and `answer at +…s`.

## Still stuck?

Run with `--debug` (`python3 server.py --debug`) to see the MCP error output, and open an [issue](https://github.com/lordraw77/infrachat/issues) with the version (shown in the sidebar) and the relevant log lines. Remove credentials before pasting.
