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

## Streaming looks broken

Some local models or older servers cannot stream tool calls. InfraChat falls back to a normal request when the server rejects streaming, but if a provider returns garbage while streaming, turn **Stream the model output** off in *Configuration > General*. Behind a proxy, make sure responses are not buffered ([Reverse proxy](reverse-proxy.md)).

## A password with a quote is rejected

A value that contains a `$` together with a `'` or a backslash cannot be stored safely in `.env` (see [Configuration](configuration.md#quoting-rules-for-env)). Change the password or avoid one of those characters.

## Stop did not stop the operation

Stop abandons the wait immediately, but a tool that already started on a host (a long command, a backup) may keep running there. Check the host, or the Proxmox task list.

## Still stuck?

Run with `--debug` (`python3 server.py --debug`) to see the MCP error output, and open an [issue](https://github.com/lordraw77/infrachat/issues) with the version (shown in the sidebar) and the relevant log lines. Remove credentials before pasting.
