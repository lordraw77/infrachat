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
| **＋ New** / **⚙ Config** / **Prompts** / **Memory** / **Hosts** / **Audit** / **Users** | Two buttons per row. Start a fresh chat, open the [configuration pages](configuration.md), your [saved prompts](prompts.md), what InfraChat has [learned](memory.md), [what was done on each server](#what-was-done-on-a-server), the [audit trail](audit.md) or the [user list](authentication.md#using-it). |
| **Chat history** | Your chats are saved, and are private to you. The list scrolls on its own, so the buttons above stay in view. Click to reopen one, `x` to delete it. The box above the list searches titles, your questions and the answers (case-insensitive); matching chats show the text around the hit. |

Searching for a word that only appears in an answer:

![Searching the chat history](assets/screenshots/history-search.png)

## Asking for things

Type a request at the bottom and press **Enter** (Shift+Enter for a new line). Examples:

- *Which VMs are stopped?*
- *Check disk usage on docker-01 and list the running containers.*
- *Snapshot VM 105 before the upgrade.*
- *Restart nginx on web-01 and show me the last 20 lines of its error log.*

InfraChat first decides whether the request needs Proxmox, Linux or both, and gives the model only those tools. Short follow-ups such as *"now restart it"* work because the router also looks at your recent messages and the tools used just before.

## Saved prompts and [variables]

Requests you send often can be kept in the **📚 Prompts** library with variables in square brackets: *Do a health check of [hosts+:@server] and flag the disks above [pct:number=85]%*. Type **/** at the start of the message (or press **📚** next to 📎), choose a prompt, fill in the form that opens — required variables are marked ●, defaults are already there, SSH servers are chosen from a list — and send. A message you type yourself with `[variables]` opens the same form; **✕ not a variable** next to a field keeps that bracket as text, and **send as typed** sends the whole message unchanged; the brackets of a pasted log (`… [preauth]`, `[WARNING]`) are never taken for variables.

![Filling in a saved prompt](assets/screenshots/prompt-fill.png)

**📚 save as prompt** under a message you sent puts it in the library; **✨ Generate** on the 📚 page lets the model write one from a description, and **🪄 Make generic** turns a request written for one host (its host name, addresses, sizes, users and passwords) into a template for any host, without the model: you choose value by value in a preview, then accept and save. While the model writes a prompt, a box shows the steps and the text as it arrives, with **■ stop**. See [Prompts](prompts.md) for the syntax.

## Plan, auto and ask

Next to **Send** you choose how the request runs:

- **📋 plan**: analysis only. The model looks around with read-only commands (anything that would change a server is blocked and not run) and ends with a report: current state, the plan step by step with the exact commands per host, risks and rollback, how to verify. Nothing is changed. Then run the plan in auto or ask mode.
- **⚡ auto**: the model does everything without asking. Destructive actions still stop for your approval if *Ask me to approve destructive actions* is on (the default).
- **✋ ask**: every command or tool call stops and shows a card with what it would run and on which host: **✓ Approve**, **✗ Deny**, or **✓ Approve all for this request** (later calls run without asking, except destructive ones). A denied action is not run and the model is told not to try it again in another form.

The mode you pick is remembered; the request shows it next to your message (📋 plan, ✋ ask). An approval card waits up to an hour; **⏹ Stop** ends the request at once. Calls that were not run (plan mode, denied) show **⛔ not run** and do not count as changes on the 🖥 Hosts page.

**Destructive actions** are those that delete VMs, containers, disks, files or backups, roll back snapshots, stop or reboot machines and services, kill processes, remove packages or users, or change firewall and network settings. They are recognised from the tool and the command, and shown with a red **⚠ Destructive action** card.

## Looking things up on the internet

When *Internet for the model* is on (*Configuration › General*), the model can look up current information instead of relying on what it remembers:

- *Aggiorna PostgreSQL su db-01 all'ultima versione*: it checks the latest version and the supported releases (**software_versions**, from endoflife.date), reads the release notes and the upgrade notes (**web_search**, **web_fetch**), then upgrades.
- *Is Debian 11 still supported?*, *What changed in Proxmox VE 9?*, *Is there a known bug for this nginx error?*

The tool calls show what was searched and which pages were read, and the answer cites its sources. Searches go through InfraChat's own SearXNG (the `searxng` service of the compose file, not reachable from outside); pages are read directly and only from public sites, never from your local network. These tools also work in **plan** mode, and **ask** mode does not stop for them: they do not touch your servers.

## Browser notifications

When a request finishes, fails, is stopped or waits for your approval while you are on another tab, window or chat, the browser shows a notification; click it to open the chat. The browser asks for permission the first time you send a request. Turn it off, or test it, in *Configuration › My preferences*.

## Attaching files and images

Click **📎** next to the message box, **paste** a screenshot with Ctrl+V, or **drop** files on the box. Up to 10 files per message, 20 MB each; the chips above the box show what will be sent (✕ removes one). You can send files without typing anything, but a question gives the model, and the image reader, something to look for.

- **Images** (PNG, JPEG, GIF, WebP): screenshots of a terminal, an error page, a dashboard, a photo of a screen. The chat model only receives text, so each image is first read by a model that can see images: it transcribes the text in it (errors, logs, configuration, tables) and describes the rest. The model is chosen in *Configuration › Models › Images*; *automatic* finds one installed in Ollama (`qwen3-vl`, `gemma3`, `llava`…). Big images are shrunk to 1600 pixels before they are sent.
- **Text files** (logs, configurations, YAML/JSON, CSV, scripts, unit files…), **PDF** and **Word (.docx)**: their text is added to the message. A long file keeps its beginning and its end (where the errors usually are); how much fits depends on the model (`INFRACHAT_ATTACH_CHARS`, 8000 characters per message with Ollama, 60 000 with cloud models). A scanned PDF has no text: attach its pages as images.

A line under your message says how each file was read (*🖼 error.png read by qwen3-vl:4b in 14s*, *📄 nginx.conf: 1,240 characters*) or why it could not be. The files stay with the chat: images are shown in the conversation, other files can be downloaded again; deleting the chat deletes them.

## Recipes: do it again on another server

When you configure something with InfraChat (a proxy, the trust of a CA, a repository, a mount), it can write a **recipe**: the procedure in general form, with parameters such as `{{proxy_url}}`, the exact commands and how to check the result. It does it on its own when the work is likely to be repeated, or when you ask:

- *Save what we just did as a recipe.*
- *Configure the proxy on docker3 like on docker2.*: it finds the recipe, fills the parameters (asks you for the missing ones) and follows it, adapting it to the new server; if it has to change something, it saves the improved version.

To apply a recipe to **several servers at once**, open it on the **🧠 Memory › Recipes** page and click **▶ run on hosts**: tick the servers, fill the parameters (or leave them to the memory) and start. A new conversation applies the recipe to each server in turn (checking first what is already in place, verifying at the end, going on if one fails) and ends with a table *server | ✓ done / ✓ already in place / ✗ failed | notes*. Many servers in one request can hit the tool-round limit (*Configuration › General*): raise it or use smaller groups.

Recipes, and **documents** such as the CA certificate of the proxy, are on the **🧠 Memory** page, where you can read, correct and write them. Under your question the line **🧠 … from memory** says which facts, recipes and documents were offered to the model. See [Memory](memory.md#recipes).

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
- Let it **save recipes** for configurations you will repeat, and correct them on the Memory page: the next server will be faster and done the same way.
- Small local models can mis-handle tool calls. If answers look wrong, try a larger model or turn streaming off (see [Troubleshooting](troubleshooting.md)).

## Copy a conversation as markdown

Every answer has two buttons: **copy answer** puts that answer on the clipboard as markdown, **copy chat** puts the whole conversation (questions, tool calls and answers) there, ready to paste into a ticket or a document.

## Incident and change reports

Under the last answer, **📝 report** asks the chat model to write a report of the conversation, in its language: summary, impact, timeline (with the times of the commands, from the audit trail), root cause, actions taken per host (the commands that changed something), resolution and current state, follow-ups. Copy it or download it as `.md`; **save the fix as a recipe** asks the model, in the same chat, to save what was done as a reusable recipe. The report is written only from what the conversation shows: read it before sharing it.

## What was done on a server

The **🖥 Hosts** page lists the servers (the configured SSH servers and every host, Proxmox node or VM a tool acted on) and, for each one, every command and tool call run on it through InfraChat: when, by whom, why, with the result and a link to the chat. **Only changes** keeps the calls that modified something (installs, edits, restarts, deletions…, recognised from the command). You can also ask in the chat: *"cosa è stato cambiato su vmpyprod01 la settimana scorsa?"* — the model looks it up with `host_history`.

## Long conversations

Every step of a request sends the conversation to the model again. When it grows beyond *Conversation sent to the model per call* (*Configuration › General*; 40 000 characters with Ollama, 300 000 with cloud models), the output of tools run for earlier requests is cut to its beginning and end, then the oldest requests are left out (the model is told what they asked). The saved chat is not changed. For a new topic, a **new conversation** is still the best choice.
