# User guide

## The main screen

![The chat view](assets/screenshots/chat.png)

The **left sidebar** shows the current setup and your chats:

| Area | What it does |
| --- | --- |
| **Logo and version** | The running version (for example `v1.7.0`) and the theme button (`auto`, `light`, `dark`). |
| **Badge** | `local only` when the model runs on a local or private-network host, `cloud (provider)` otherwise. |
| **Provider** and **Model** | Switch the LLM provider and model. Changing the provider starts a new chat. |
| **Active MCPs** | The tool servers that are running and how many tools each exposes. Expand one to see the tool names. |
| **Account** | Your name; click it for your profile and password, the power button signs you out. See [Authentication and users](authentication.md). |
| **New conversation** / **Configuration** / **Memory** / **Audit trail** / **Users** | Start a fresh chat, open the [configuration pages](configuration.md), what InfraChat has [learned](memory.md), the [audit trail](audit.md) or the [user list](authentication.md#using-it). |
| **Chat history** | Your chats are saved, and are private to you. Click to reopen one, `x` to delete it. The box above the list searches titles, your questions and the answers (case-insensitive); matching chats show the text around the hit. |

Searching for a word that only appears in an answer:

![Searching the chat history](assets/screenshots/history-search.png)

## Asking for things

Type a request at the bottom and press **Enter** (Shift+Enter for a new line). Examples:

- *Which VMs are stopped?*
- *Check disk usage on docker-01 and list the running containers.*
- *Snapshot VM 105 before the upgrade.*
- *Restart nginx on web-01 and show me the last 20 lines of its error log.*

InfraChat first decides whether the request needs Proxmox, Linux or both, and gives the model only those tools. Short follow-ups such as *"now restart it"* work because the router also looks at your recent messages and the tools used just before.

## Watching it work

![Streaming an answer](assets/screenshots/chat-streaming.png)

**Navigating long conversations.** A small rail at the right edge of the chat has one tick per message: click a tick to jump to it, use the arrows for the previous or next message, and the round button at the bottom to return to the latest one. While you scroll up to re-read something the view stays where it is, even if the model is still writing.

- Tool calls appear as soon as the model issues them, with a running time and a ✓ or ✗ when they finish.
- The answer is **streamed token by token** with a blinking cursor. Text the model writes *before* calling a tool is not kept, only the final answer is.
- Click a tool call to see its **arguments** and the **raw result**.

![Tool calls with their results](assets/screenshots/chat-tools.png)

Below each answer you see the total time and the tokens used.

## Leaving the chat while it works

A request keeps running on the server when you open another page (Configuration, Users, Audit trail, Profile), switch to another chat, start a new one or even reload the browser. Come back to the chat and it picks up where it is: the tool calls so far and the answer being written. Chats with a request in progress are marked with a blinking dot in the history. You can start a request in another chat meanwhile (model and provider cannot be changed while any request is running).

## Stopping a request

Press **Stop** while a request is running. It interrupts a slow model response or a slow tool within about a second. A tool that has already started may still finish on the target host (InfraChat tells you so), so check long-running operations.

If the model keeps calling tools without finishing, InfraChat stops it after a limit (20 rounds by default) and says so. Change the limit in *Configuration > General*.

## Themes

The theme button cycles through `auto` (follow the system), `light` and `dark`.

![Light theme](assets/screenshots/chat-light.png)

## Several people at once

Each person signs in with their own account and has their own chats; several people can chat at the same time (a configuration change waits until nobody has a request running). Provider, model, MCP servers and the rest of the configuration are **shared**: if someone changes the model, it changes for everyone. Everything anyone does is recorded in the [audit trail](audit.md).

## Good practice

- Start with read-only questions to see how the model behaves.
- Ask for **confirmation of destructive actions** in your wording ("show me what you would delete first"). The model is told to ask before destructive operations, but this is an instruction, not a hard guard.
- Prefer a **least-privilege** Proxmox token and SSH users. See [Security](security.md).
- Small local models can mis-handle tool calls. If answers look wrong, try a larger model or turn streaming off (see [Troubleshooting](troubleshooting.md)).

## Copy a conversation as markdown

Every answer has two buttons: **copy answer** puts that answer on the clipboard as markdown, **copy chat** puts the whole conversation (questions, tool calls and answers) there, ready to paste into a ticket or a document.
