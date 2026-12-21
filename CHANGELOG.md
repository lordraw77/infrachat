# Changelog

All notable changes to InfraChat are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [semantic versioning](https://semver.org/).

## [Unreleased]

## [1.17.3] - 2026-12-21

### Added
- **✕ not a variable** in the form of a typed message: a bracket that is text (a log, a command) is kept as it is; the form keeps the other variables, and with none left the message is sent as typed.

### Fixed
- **Pasted logs opened the variables form**: in a line of a log (starting with a timestamp such as `Dec 21 09:54:48`, or with `host process[pid]:`) brackets such as `[preauth]`, `[WARNING]`, `[UFW BLOCK]` are text, never variables.
- **“this looks like it contains a secret: “PASSWD: …””** on prompts with a sudoers rule (`user ALL=(ALL) NOPASSWD:ALL`): `NOPASSWD:` is a sudoers tag, not a password. The audit trail and the debug log no longer mask it either (`NOPASSWD:••••••••`).

## [1.17.2] - 2026-12-21

### Fixed
- **“this looks like it contains a secret”** on prompts with a cloud image file name with a date (`CentOS-Stream-GenericCloud-10-20251020.0.x86_64.qcow2`) or an SSH public key (`ssh-ed25519 AAAA…`): neither is taken for a token any more (also in the memory). The message of the prompt editor and of 🪄 make generic now says what looks like a secret (`“password: …”`, or the first 8 characters of the word).

## [1.17.1] - 2026-12-21

### Changed
- **Sidebar**: the page buttons are two per row (**＋ New** for a new conversation, **⚙ Config** for the configuration, **🕘 Audit** for the audit trail; the full names are in the tooltips), and the chat history scrolls inside the sidebar instead of the whole page.

## [1.17.0] - 2026-12-20

### Added
- **More detailed log.** Every call to a model provider writes a `llm →` line when it is sent (who asked, provider and model, messages, characters, tools, streamed) and a `llm ←` line when it answers (seconds, finish reason, tokens, characters of text, tool calls) or `llm ✗` with the error; tool runs also log the size of their result; ✨ Generate logs each try and step (`prompt generate: …`). New **Log detail** setting (Configuration → General, `INFRACHAT_LOG_LEVEL=info|debug`): *debug* adds every API request (path, status, time), the embedding calls and short previews of messages, replies, tool arguments and results, with secrets masked.
- **✨ Generate and ✨ turn values into variables show what the model is doing**: a box with provider and model, time elapsed, the steps (asking, reply not a template, syntax errors, asking to fix) and the text as the model writes it, and **■ stop** to stop the call. API: `POST /api/prompts/generate` with `stream: true` answers NDJSON events (`start`, `step`, `token`, `done`, `error`).

### Upgrade notes
- New module `llmlog.py` (added to the `Dockerfile`). New optional variable `INFRACHAT_LOG_LEVEL` (default `info`).

## [1.16.0] - 2026-12-20

### Added
- **🪄 Make generic** in the prompt library (and in the editor): a request written for one host becomes a template for any host, **without the model**. The values are found in the text — labelled values (`- Node: pve-02`), host names, IP addresses (`/prefix` split, networks), gateway, MAC, sizes and cores (`64 GB`, `50G`, `16 cores`, unit kept), `user / password` lines and `password: …`, storage, bridges, image files, configured SSH servers (`@server`) — and the same value elsewhere becomes the same variable. A preview lists them: tick or untick, rename, keep the value as the default or ask it every time (host names, addresses and passwords are asked; **a password is never a default** and is masked), add a value by hand; **✓ Accept and save** or **✎ open in editor**. API `POST /api/prompts/generalize` (nothing stored or audited).

### Fixed
- **Saving a prompt** also checks the defaults and choices of its variables for secrets: `[key=<token>]` was accepted because the check skipped everything in brackets.

## [1.15.0] - 2026-12-20

### Added
- **📚 Prompt library.** Requests you send often, saved with **[variables]** in square brackets: `[host]` (required), `[service?]` (optional), `[port=5432]` (default), `[hours:number]`, `[distro:debian|rhel=debian]` (choice), `[host:@server]` / `[hosts+:@server]` (one or several of the SSH servers), `[vm:@vm]` (a Proxmox VM or container), `\[text]` (not a variable). The variables are **extracted when the prompt is saved** and stored with it, so a recalled prompt already knows its fields; label and help are written per variable. An optional variable left empty is removed, with its line when every variable on it is empty. Brackets in code, markdown links, checkboxes, shell tests (`[ -f x ]`), array indexes and prose are not variables. Errors (unknown type, two different definitions of one name, type written after the default…) are shown with their line and block the save.
- **Using a prompt**: type **/** at the start of the message (↑ ↓ Enter) or press **📚** next to 📎; a form above the message box shows the variables (● required, defaults filled in, a list of the SSH servers, checkboxes for several), a preview, **Send** (Ctrl+Enter) once the required ones are filled and **✎ edit before sending**. The server fills in the text and checks the values (numbers, choices, configured servers). A prompt can have its own mode (plan, auto, ask), used for that request only.
- **A message typed with [variables]** opens the same form; **send as typed** sends it unchanged. **📚 save as prompt** under every message you sent.
- **✨ Generate**: the chat model writes a prompt from a description, or (**✨ turn values into variables** in the editor) turns the concrete values of a request into variables; it is asked once to fix its syntax errors, and the result opens in the editor, not saved.
- **＋ Examples**: six shared prompts to start from (Health check, Pending updates, Service logs, Certificate expiry, Proxmox backup status, Restart a service).
- Private or shared prompts, unique names per place, search, duplicate, export and import as JSON. Audit category `prompt` (`add`, `edit`, `delete`, `use`, `generate`, `examples`, `export`, `import`). API `GET/POST /api/prompts`, `GET/PUT/DELETE /api/prompts/{id}`, `POST /api/prompts/parse`, `POST /api/prompts/render`, `GET /api/prompts/choices`, `POST /api/prompts/generate`, `POST /api/prompts/examples`, `GET /api/prompts/export`, `POST /api/prompts/import`. Documentation page [Prompts](docs/prompts.md).

### Upgrade notes
- `infrachat.db` gains a `prompts` table, created automatically at the first start. The library starts empty: **＋ Examples** adds the example prompts.

## [1.14.1] - 2026-12-16

### Added
- **Proxy and CA for the internet tools only**: *Proxy for the internet tools* and *CA bundle* in *Configuration › General › Internet* (`INFRACHAT_WEB_PROXY`, `INFRACHAT_WEB_CA_BUNDLE`) are used by `web_fetch` and `software_versions` and by nothing else, so Ollama, Proxmox and the SSH servers never go through the corporate proxy; the CA bundle lets them work behind a proxy that inspects TLS (by default the certifi bundle is used, not the system one). The test button says through which proxy endoflife.date was reached; errors now include the reason (proxy, certificate). *Internet behind a corporate proxy* in the configuration guide, with the SearXNG side (`outgoing.proxies`).

### Fixed
- **Test the current settings** showed `search: ✗ undefined` when SearXNG answered without results: it now says that SearXNG could not reach its search engines, lists them with SearXNG's reason (timeout, HTTP error…) and points to `outgoing.proxies`; `web_search` gives the model the same explanation instead of "try other words".

## [1.14.0] - 2026-12-14

### Added
- **Internet for the model** (opt-in, *Configuration › General › Internet*). Three tools: **web_search** (through SearXNG), **web_fetch** (a public page, text file, JSON or PDF as text, about 12 000 characters at a time; local-network addresses refused, also after a redirect; at most 3 MB) and **software_versions** (latest version, release cycles, support and end-of-life dates of ~490 products from endoflife.date: postgresql, debian, proxmox-ve, rhel, nginx, kubernetes…, with common aliases and suggestions for unknown names). They are given to the model whatever the routing, also in plan mode, and ask mode does not stop for them. The system prompt asks to use them for anything that changes over time and to cite sources. **Test the current settings** tries both. Variables `INFRACHAT_WEB_SEARCH`, `INFRACHAT_SEARXNG_URL`, `INFRACHAT_SOFTWARE_VERSIONS`; `POST /api/web/test`.
- **Bundled SearXNG**: a `searxng` service in `docker-compose.yml` (pinned image, not published on the host, JSON format enabled, no limiter, capabilities dropped) configured by `searxng/settings.yml`; set `SEARXNG_SECRET` in `.env`.

### Upgrade notes
- `docker compose up -d` now also starts `infrachat-searxng`. Set `SEARXNG_SECRET` in `.env` (e.g. `openssl rand -hex 32`); with the image from Docker Hub, take `searxng/settings.yml` from the repository. Behind a corporate proxy, set `outgoing.proxies` in `searxng/settings.yml` and `HTTPS_PROXY` for InfraChat. The internet tools stay off until turned on in *Configuration › General*.

## [1.13.1] - 2026-12-14

### Changed
- The search boxes of the 🖥 Hosts page and of *Configuration › SSH servers* have a **✕** to clear them (Esc clears them too), in every browser.
- The plan / auto / ask selector next to *Send* is a quiet segmented control: text only, the active mode in its own colour (blue, green, amber) with an underline and a light tint instead of a solid block, the same height as *Send*; readable colours in the light theme too.

## [1.13.0] - 2026-12-14

### Added
- **Chat modes: plan, auto, ask** (next to *Send*, remembered per user). **Plan**: analysis with read-only commands only (calls that would change a host are blocked by the server and not run) and a final report with the plan per host, risks, rollback and verification. **Auto**: everything runs without asking. **Ask**: every infrastructure tool call stops on a card (what, where, the command) until the user clicks ✓ Approve, ✗ Deny or ✓ Approve all for this request. The system prompt follows the mode (no confirmations asked in the text). `POST /api/chat` takes `mode`; new events `approval`, `approval_result`; `POST /api/chats/{id}/approval`.
- **Approval of destructive actions, enforced by the server** (roadmap S1): deleting VMs/containers/disks/files/backups, rollbacks, stopping or rebooting machines and services, killing processes, removing packages or users, firewall and network changes are recognised from the tool and the command and wait for the user's approval, in auto mode too, while *Ask me to approve destructive actions* is on (default; per user). Denied or blocked calls show *⛔ not run*, are audited with status `blocked` and are not counted on the Hosts page.
- **Browser notification** when a request finishes, fails, is stopped or waits for an approval while the page is not in view (click to open the chat); per user, on by default.
- **Configuration › My preferences** (per user, `GET/PUT /api/prefs`): mode of new requests, approval of destructive actions, browser notifications (permission status and a test). Audit actions `chat/approval.request`, `chat/approval`, `prefs/change`.

## [1.12.2] - 2026-12-14

### Changed
- **🖥 Hosts page redesigned.** Each call is a compact block: time, user, *change* / *check*, tool and status on one line, the command on one line (cut with "…", whole when opened), the purpose below; calls are grouped by day, failed ones marked in red; the opened call shows the full command, arguments, hosts, time and duration, and the result. The host list shows the last use and the counts as badges, hosts never touched are dimmed and listed last; the page uses the full width.

### Added
- *Configuration › SSH servers*: **search** by name, host, user, tag or VMID (every word must match; the title shows *N of M*).

## [1.12.1] - 2026-12-14

### Changed
- *Configuration › SSH servers*: **Edit** opens the server in a modal dialog (the page behind is blocked, Esc or Cancel closes it without saving, a save error is shown in the dialog and keeps it open); the form below the list is only for adding a new server.

## [1.12.0] - 2026-12-11

### Added
- **Why each memory item was given.** The 🧠 list under a request says why every fact was chosen (*named in the request*, *general*, *about: certificati*, *linked to a host named*) and why every recipe and document was offered (shared words, the host it belongs to, similarity), so a model going off topic can be traced to what it was shown.
- **👎 Wrong facts.** A fact can be marked wrong from the 🧠 list (↶ undoes it) or seen on the Memory page: it is no longer given to the model and is offered for deletion. Confirming it in a chat or editing it clears the mark; an old chat read again does not. `POST /api/memory/facts/{id}/dispute`, audit actions `fact.dispute`, `fact.confirm`.
- **Memory › Cleanup.** Suggested fixes applied one at a time or all together: facts marked wrong, near-duplicates (same value under two attribute names, e.g. `ca_trust_debian_path` / `ca_trust_store_path_debian`), general facts that are about a known host (moved to it). `GET/POST /api/memory/cleanup`, audit action `fact.move`.
- **Possibly outdated facts.** A fact not confirmed for 180 days (`INFRACHAT_MEMORY_STALE_DAYS`) shows **⏳ old** and is given to the model as *not confirmed since…: verify it*.
- **🖥 Hosts: what was done on each server.** A new page lists the servers and, for each one, every command and tool call run on it through InfraChat (when, by whom, why, result, link to the chat), with an *only changes* filter (installs, edits, restarts… recognised from the command). The chat model can answer *"what was changed on X?"* with the new `host_history` tool. Tool calls are now audited with the hosts they acted on (`detail.hosts`, the label of the SSH server rather than its number, which can change); older entries are resolved with the current server list. `GET /api/hosts`, `GET /api/hosts/history`.
- **Run a recipe on several servers.** *Memory › Recipes › ▶ run on hosts*: tick the servers, fill the parameters, and a new conversation applies the recipe to each server in turn (checking what is already in place, verifying, carrying on after a failure) and ends with a ✓/✗ table per server.
- **📝 Incident / change report.** Under the last answer: the chat model writes a report of the conversation (summary, impact, timeline with the times of the commands from the audit trail, root cause, actions per host, resolution, follow-ups) in the conversation's language; copy it, download it as `.md`, or ask to save the fix as a recipe. `POST /api/chats/{id}/report`, audit action `chat/report`.
- **Similarity model (optional).** An embedding model on the memory provider (`INFRACHAT_MEMORY_EMBED_MODEL`, e.g. `nomic-embed-text`; *Configuration › Models › Memory*) also offers recipes and documents close in meaning to the request, above `INFRACHAT_MEMORY_EMBED_MIN` (0.6). Vectors are cached in `memory.db`; on failure words are matched as before.

### Changed
- **Long conversations stay within the model's context.** Every step used to send the whole history again, with tool output of up to 20 000 characters each, so long chats overflowed small local models and got slow. Now the output of tools run for earlier requests is cut to its beginning and end, and when the conversation is still too long the oldest requests are left out (the model is told what they asked, every tool result keeps its call). The saved chat is unchanged. *Configuration › General › Conversation sent to the model per call* (`INFRACHAT_HISTORY_CHARS`; 40 000 characters with Ollama, 300 000 otherwise).
- **General facts by topic.** Only the core `infrastructure` facts (proxy, DNS, gateway, domain, NTP, timezone) are given with every request; the others only when the request shares words with them (all of them while there are 12 or fewer). With a large memory this removes most of the noise (*36 of 179 facts* for a question about one host).
- The 🧠 line says *limit reached* only when facts of the host named in the request were left out, the only case where raising the limit helps; otherwise it says how many less relevant facts were left out.

### Upgrade notes
- `memory.db` gains two columns (facts marked wrong) and an `embeddings` table, added automatically at the first start.

## [1.11.1] - 2026-12-11

### Fixed
- **The memory follows the host you are asking about.** The facts given to the model were chosen from the last seven messages of the chat, so a server discussed earlier (*the production VM to extend*) kept filling the prompt after the conversation moved to another one. When the newest message names a host, only that host and its neighbours are used; a follow-up that names none (*"e quanta RAM ha?"*) still uses the earlier ones.
- **The facts of the host asked about come first.** The general `infrastructure` facts were placed first and, when numerous, used up the whole budget (*36 of 179 facts*) before the facts of the named host; now the named host comes first, then the general facts, then the neighbours.
- **Only matching recipes and documents are offered.** With eight or fewer, all of them were listed on every request, and the model tended to follow an unrelated procedure. Now a recipe or document is listed only when it shares words with the newest message (or else with the recent conversation), or belongs to the host asked about; verbs common to every request (*installa*, *controlla*, *verifica*, *check*…) do not count as a match.
- Memory export/import: recipes and documents are covered by the tests and counted in the audit trail; the documentation describes them.

## [1.11.0] - 2026-12-11

### Added
- **Recipes.** Reusable, parameterised procedures (*Configure system proxy (Debian/Ubuntu)*) with goal, where they apply, `{{parameters}}`, numbered steps with exact commands and files, and verification. The chat model saves one after a configuration likely to be repeated, or when asked (`recipe_save`); the background extraction learns them from the history too. Recipes matching a request are listed in the prompt; the model fetches one (`recipe_find`), applies it to the new server and saves an improved version when it has to deviate (previous steps kept). Hand-written or chat-written recipes are never replaced by the extractor. Memory page tab *Recipes*; `GET/POST /api/memory/recipes`, `PUT/DELETE /api/memory/recipes/{id}`.
- **Documents.** Reference texts in the memory: public certificates (a proxy's CA to trust on new hosts), configuration files, scripts, optionally tied to an entity and listed to the model when a request is about it (`document_get`, `document_save`). Private keys and credentials are refused; up to 256 KB each. Memory page tab *Documents* (create from a file, download); `/api/memory/documents` endpoints.
- **The history is read again when the extractor learns something new.** Each chat remembers the extractor version that read it; at start-up the chats read by an older one are read again from the start (once), so the existing history produces recipes and documents too. PEM certificates found in the chats (attachments, files read by a tool, pasted) become documents verbatim; configuration files and scripts proposed by the extractor are kept only if their text is really in the chat. The chat model can start a re-read when asked (`memory_rescan`).
- Export/import of the memory includes recipes and documents; the 🧠 line in the chat also lists the recipes and documents offered.

### Fixed
- An image model that does not answer in time is reported as too slow (with a hint to pick a faster or cloud one), instead of suggesting that it cannot read images.

### Upgrade notes
- At the first start every chat is read again once (the extractor now also finds recipes and documents): with a local model on CPU this takes time and keeps Ollama busy, like the first start of 1.9.0. Choose a faster memory model in *Configuration › Models* first if needed.

## [1.10.0] - 2026-12-10

### Added
- **Files and images in the chat.** Attach up to 10 files to a message with 📎, by pasting (Ctrl+V a screenshot) or by dropping them. Text files (logs, configs, YAML/JSON, CSV, scripts…), PDF (new dependency `pypdf`) and Word `.docx` are converted to text and added to the message (long files keep beginning and end, `INFRACHAT_ATTACH_CHARS`). Images are read by a vision model that transcribes their text and describes them, so any chat model can use them: chosen in *Configuration › Models › Images* (`INFRACHAT_VISION_PROVIDER`, `INFRACHAT_VISION_MODEL`), automatic by default (a vision model installed in Ollama such as `qwen3-vl`). Files are kept with the chat (`data/uploads/`), images are shown in the conversation, the others can be downloaded; deleting the chat deletes them. New event `attachment`, new endpoint `GET /api/chats/{id}/files/{file}`, audit action `chat/attachment`.
- **Configuration › Models.** A new tab to choose the chat model and the memory model from drop-down lists of the models each provider offers (new `GET /api/models?provider=`). The memory model moved here from *General*. The *Model* fields of *LLM providers* suggest the provider's models.
- **Memory export and import.** *⬇ Export* downloads the memory as JSON (shared facts, your private ones, entities with aliases, chats already read); *⬆ Import* merges such a file (`GET /api/memory/export`, `POST /api/memory/import`). Facts already known are kept, private facts become private to the importing user, secrets are refused.
- **How much memory the model gets is configurable.** *Configuration › General* sets the facts and characters of memory given to the model per request (`INFRACHAT_MEMORY_FACTS`, default 60; `INFRACHAT_MEMORY_CHARS`, default 6000): raise them for large infrastructures and big-context models. The chat line says *🧠 N of M facts* when the limit left some out. The size of the pieces read by the memory extractor (`INFRACHAT_MEMORY_CHUNK`) and the text of attached files per message (`INFRACHAT_ATTACH_CHARS`) can be set there too.
- **See what the memory told the model.** The *🧠 N facts from memory* line under a question opens to list the facts given to the model for that request (entity, attribute, value, 🔒 for private ones), with a link to the Memory page. The `memory` event now carries the list (`items`).
- **Memory graph navigation.** Zoom (wheel, ＋/－), drag to move, *fit*, *find an entity*, and *only linked entities* to hide the entities without relations. Groups of linked entities are packed side by side instead of being spread on a ring; labels keep a readable size at every zoom level.

### Changed
- **Memory: cleaner facts from small models.** Different spellings of the same attribute are stored under one name (`ip_address`, `ipv4` → `ip`; `vm_id`, `ctid` → `vmid`; `proxmox_node` → `node`; `nameserver` → `dns_servers`…), so an entity no longer gets the same IP twice. Free/available space (`filesystem_avail`, `available_disk`…) counts as transient and is not remembered. The `infrastructure` entity always keeps its own kind. When the model answers in prose instead of JSON, the extractor asks once more for the JSON only before giving up on the chat.

### Upgrade notes
- New Python dependency `pypdf` (PDF attachments): it is installed by the image build. If you run from source, `pip install -r requirements.txt`.
- Images are read by a vision model. With Ollama, install one (for example `ollama pull qwen3-vl:4b`): *Automatic* picks it up. Without one, images are sent to the chat model, which fails if it cannot see images; text files, PDF and Word files need no model.
- The memory model moved from *Configuration › General* to *Configuration › Models*. Facts already stored with duplicate spellings (`ip` and `ip_address`) are not merged: delete the extra ones on the Memory page.
- Nothing else to migrate: attachments are stored in the data volume under `uploads/`.

## [1.9.0] - 2026-12-10

### Added
- **Long-term memory.** InfraChat learns durable facts about the infrastructure (IPs, DNS, proxies, gateways, OS, roles, services, config paths, conventions) and gives the relevant ones to the model in every request. A model reads the chat history in the background (all the existing chats at the first start, then each new turn); during a chat the model can also record, look up and delete facts (`memory_save`, `memory_search`, `memory_forget`). Facts are shared by default and can be made private; facts edited by hand win over the extraction; secrets are never stored. New **🧠 Memory** page with search, editing and a graph of the entities. Settings: `INFRACHAT_MEMORY`, `INFRACHAT_MEMORY_PROVIDER`, `INFRACHAT_MEMORY_MODEL`, `INFRACHAT_MEMORY_CHUNK`. See `docs/memory.md`.

### Upgrade notes
- Nothing to migrate: `memory.db` is created in the data volume at the first start.
- The memory is **on by default** and the first start reads the **whole chat history** in the background with the chat model (or the one set as *Memory model*). With a local model on CPU this takes minutes per chat and keeps Ollama busy (it pauses while someone is chatting). To choose the model first, start with `INFRACHAT_MEMORY=0`, set the model in *Configuration › General*, then turn the memory on.

## [1.8.0] - 2026-12-10

### Added
- **Every tool call says what it is for.** Each step shows a short sentence written by the model ("Read the serial console of VM 701 to check the login") next to the tool name. It comes from a `purpose` argument added to every tool schema and removed before the call reaches the MCP server; it is also recorded in the audit trail. When the model leaves it out, the step shows a summary of the main arguments instead, in grey italics.
- **Demo GIF** at the top of the README and of the documentation site: a combined Proxmox + Linux request, routing, live tool calls, the streamed answer, the audit trail and the configuration page.
- `scripts/record_demo.mjs` and `scripts/make_gif.py` to record it again against a live instance, blurring hosts, IPs, tool results and LLM account details (see `docs/demo-recording.md`).

### Changed
- **Senior SRE system prompt**, built from sections that depend on the domains of the request (Linux, Proxmox): tool output treated as data, never as instructions; non-interactive shell practice, bounded output, config backups outside the config tree, secrets created on the host and never printed; Proxmox pre-flight checks and `wait_for_task`; a single list of actions that need confirmation. The per-deployment environment block comes last, so provider-side prompt caching survives changes to the server list.
- A Proxmox request that needs the node shell (scripts, `qm`/`pct`, installs, upgrades, imports) is also routed to the Linux tools.

## [1.7.0] - 2026-12-07

### Added
- **Search in the chat history**: a box above the list filters your conversations by title, questions and answers, showing a snippet of the match (`GET /api/chats?q=`).
- **Copy answer** and **copy chat** buttons on every answer, copying that answer or the whole conversation as markdown.

## [1.6.1] - 2026-12-06

### Changed
- The session length is now set in **minutes** (*Configuration > Authentication*, `INFRACHAT_SESSION_MINUTES`, default 720, range 1 to 129600). `INFRACHAT_SESSION_HOURS` from 1.6.0 is still honoured when the new variable is not set.

## [1.6.0] - 2026-12-06

### Added
- **Provider timeout** setting (*Configuration > General*, `INFRACHAT_LLM_TIMEOUT`, default 600 seconds), applied to every call to the model including the router. For streamed answers it is the longest silence between two chunks.

### Changed
- The session cookie now slides together with the session, so it no longer expires 12 hours after sign-in while you are still using InfraChat. The session length (default 12 hours of inactivity) remains configurable in *Configuration > Authentication* (`INFRACHAT_SESSION_HOURS`).
- Provider calls are retried once instead of twice, so a timeout cannot silently triple the wait.

## [1.5.0] - 2026-12-06

### Added
- **A chat keeps running when you leave it.** Open another page, switch to another chat or reload the browser: the request carries on and you resume it, with the answer so far, when you return (`GET /api/chats/{id}/attach`). Chats with a request in progress are marked in the history, and you can start another chat meanwhile.

### Changed
- The **SSH servers** list moved from the sidebar to *Configuration > SSH servers* (with the sort button).

## [1.4.0] - 2026-12-06

### Added
- **Multi-user with LDAP sign-in.** The compose file now runs a light LDAP server ([lldap](https://github.com/lldap/lldap)); any LDAP server can be used instead. Sign-in page with **self-registration**, a **Users** page (add, edit, reset password, delete, online status) and a **profile** page with **password change**. There are no internal permissions: if you can sign in you can do everything. Chats are private to their owner; chats saved before this release go to the first person who signs in.
- **Audit trail**: one central, append-only history of every sign-in, message, answer, model call, tool call (arguments and result) and configuration change, with user, address, browser and session. Searchable, filterable, live, exportable to CSV/JSON. Secrets are masked.
- *Configuration > Authentication* tab. Directory settings are tested before they are saved and rolled back on failure.
- Login throttling, hashed session tokens, `HttpOnly`/`SameSite` cookie, registration rate limit.

### Changed
- Several users can chat at the same time (one request per chat); a configuration change still waits for the agent to be idle. **Stop** now stops only your own request.
- New services in `docker-compose.yml` and three required secrets in `.env`: `INFRACHAT_LDAP_BIND_PASSWORD`, `LLDAP_JWT_SECRET`, `LLDAP_KEY_SEED` (see `.env.example`). Without an LDAP URL, or with `INFRACHAT_AUTH=off`, InfraChat behaves as before (no sign-in).

## [1.3.0] - 2026-12-05

### Added
- **Conversation navigation rail** next to the scroll bar: previous/next message buttons, one tick per message (your messages, answers, errors) with the current one highlighted, click to jump, and a floating button to jump to the latest message.

### Changed
- The chat view only follows the answer while it is at the bottom: scrolling up to re-read something is no longer undone by every streamed token.

## [1.2.0] - 2026-12-05

### Added
- **Keyword routing first**: deciding between the Proxmox and Linux tools no longer costs a model call when a keyword matches. A new setting (*Configuration > General*, `INFRACHAT_ROUTER_HEURISTIC`) turns it off to always ask the model.
- **Cache** for the model's routing decisions and the model list, in memory by default or in **Redis** (`INFRACHAT_REDIS_URL`), with lifetime, statistics and a *Clear cache* button. An unreachable Redis falls back to memory.

## [1.1.1] - 2026-12-05

### Fixed
- The page froze while an answer was streaming when the text contained a table row that was not complete yet (for example `| Node | ...` before its separator line): the Markdown renderer looped forever.

### Added
- Diagnostic log lines (`docker compose logs -f`) for requests, routing, LLM streaming (time to first token, chunks) and tool calls, and matching timings in the browser console.

## [1.1.0] - 2026-12-05

### Added
- **Token streaming**: answers appear token by token with a live cursor. InfraChat falls back to a normal request automatically if the provider rejects streaming; it can be turned off in *Configuration > General*.
- **Documentation**: a user guide with screenshots, published as a **GitHub Pages** site and as the **GitHub wiki** from the same sources (`docs/`), plus an overview on Docker Hub.
- **CI/CD**: GitHub Actions for tests, the frontend build, and tagged releases that publish a **multi-architecture** (`linux/amd64`, `linux/arm64`) image to Docker Hub, refresh the Docker Hub overview and create the GitHub Release.
- **Test suite** (pytest) covering the MCP client, tool registry, router, `.env` handling, the API, **Stop** and streaming.
- Demo server with fake data and a Playwright script to regenerate the screenshots.
- InfraChat logo as favicon, web-app icons and in the sidebar.
- `CHANGELOG.md` and a **Reverse proxy** guide.

### Changed
- The *General* settings tab is laid out as one field per row, with its explanation underneath.
- The router keyword heuristic now recognizes plurals (`VMs`, `containers`, `services`, ...).

### Fixed
- A value ending with (or containing) a backslash, such as `tail\`, was written to `.env` in a form that python-dotenv could not parse, breaking the whole file. Values with a backslash or a quote are now double-quoted with escapes.
- Writing `.env` compared new values with the process environment instead of the file, so removing a variable that was only present in the file did nothing.
- The error of a crashed MCP now includes its last output; the last stderr lines could previously be missing.

## [1.0.0] - 2026-12-04

First versioned release.

### Added
- Configurable **limit on tool-call rounds** per request (default 20), in *Configuration > General*.
- Configuration page organized in **horizontal tabs**.
- `INFRACHAT_ALLOWED_ORIGINS` for deployments behind a reverse proxy that rewrites `Host`.
- Semantic versioning: `VERSION` file, shown in the GUI and `/api/status`, image labels.

### Changed
- The server **starts even when no MCP is available**, so the configuration can be fixed from the GUI; chat answers `503` with guidance.
- The tool registry is copy-on-write; an MCP restart swaps the new client in atomically.
- The router uses recent messages and the domains of recent tool calls to resolve follow-ups ("restart it").
- `.env` values containing a single quote can be saved; the Linux MCP receives its server variables unquoted.

### Fixed
- A crashed MCP is detected immediately and restarted on the next call instead of hanging for up to 10 minutes.
- **Stop** interrupts slow model and tool calls.
- Changing the model during a running request is refused.
- The process of an MCP that fails to start is no longer leaked.
