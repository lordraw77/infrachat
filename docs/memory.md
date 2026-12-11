# Memory

InfraChat remembers what it learns about your infrastructure: IP addresses, DNS servers, proxies, gateways, operating systems, the role of each host, which services run where, config file locations, conventions you stated. The next time a request mentions a host, the model already knows these facts and does not have to discover them again.

## How it learns

- **From the history.** At start-up, and every time an answer ends, a model reads the conversations (or the part of them not read yet) and extracts the durable facts. Transient state (load, free memory or disk space, running processes), log content and guesses are left out. Different spellings of an attribute are stored under one name (`ip_address` → `ip`, `vm_id` → `vmid`…), and if the model does not answer in JSON it is asked once more before the chat is marked as failed. The first start after an upgrade reads the whole existing history in the background.
- **During the chat.** The model has a `memory_save` tool: when it discovers a fact or you correct one ("the proxy is now proxy2.lan:3128"), it records it at once. `memory_search` looks up facts that were not put in the prompt, `memory_forget` deletes a wrong one. It also writes [recipes](#recipes) (`recipe_save`) and keeps [documents](#documents) (`document_save`).
- **By hand**, from the **🧠 Memory** page.

**Reading the history again.** At every start InfraChat queues the chats with messages not read yet. When a new version teaches the extractor something new (1.11.0: recipes and documents), the chats read by the older version are read again from the start, once: facts already known are kept, the new recipes and documents are added. On the Memory page **Read new messages** does the same at any moment and **Re-read all history** reads every chat from the start; you can also ask in the chat (*"rileggi tutte le chat per aggiornare la memoria"*: the model calls `memory_rescan`).

**Certificates and documents from the history.** PEM certificates that appear in a chat (an attached `.crt`, a file read with a tool, a pasted certificate) are kept as documents exactly as they are, named after their file. The extractor can also propose a configuration file or a script, accepted only if its text appears as it is in the conversation, so a model cannot invent one.

## How it is used

For each request, InfraChat adds to the system prompt, in this order:

1. **named**: the facts of every entity your newest message names (by name, alias, or a value such as its IP). Hosts named only earlier in the chat count when the newest message names none (a follow-up such as *"e quanta RAM ha?"*);
2. **general**: the core facts of the entity `infrastructure`: proxy, DNS, gateway, domain, NTP, timezone (all of them while there are 12 or fewer);
3. **topic**: the other `infrastructure` facts that share words with the request (*"installa i certificati"* brings the `ca_*` facts, *"patroni"* its conventions); the rest is left out and the model can find it with `memory_search`;
4. **linked**: the direct neighbours of the named entities in the graph.

Recipes and documents are offered only when they share words with the request (verbs such as *installa*, *controlla*, *verifica* do not count), belong to the host asked about or, with a similarity model, are close in meaning. Facts not confirmed for 180 days (`INFRACHAT_MEMORY_STALE_DAYS`) are marked to the model as *not confirmed since…: verify it*; facts marked 👎 wrong are not given at all. The model is always told that facts can be outdated and must be verified before changing anything.

How much is given is set in *Configuration › General*: at most 60 facts and 6000 characters by default (`INFRACHAT_MEMORY_FACTS`, `INFRACHAT_MEMORY_CHARS`). Raise the limits for a large infrastructure and a model with a big context, keep them low with small local models.

In the chat, the line **🧠 N facts · recipes · documents from memory** under your question opens to show exactly what was given to the model for that request and **why** (*named in the request*, *general*, *about: certificati*, *linked*; for recipes and documents the shared words, the host, or the similarity). **⏳ old** marks a fact not confirmed for a long time; **👎** marks a fact as wrong (↶ undoes it). The line says *limit reached* only when facts of the host you named were left out — that is when raising the limit helps; otherwise it says how many less relevant facts were left out.

## Entities, facts and the graph

An **entity** is anything facts are about: a host, a VM, a container, a service, a network, a storage, a cluster, a site. A **fact** is `entity · attribute = value` with a one-sentence statement, for example `docker-01 · http_proxy = http://proxy.lan:3128`. When the value is another entity (`vm-105 · node = pve2`) the fact is also an edge of the **graph** shown on the Memory page.

A single-valued attribute (`ip`, `os`, `dns_servers`) has one value: a new value replaces the old one, which stays visible as *was …*. Multi-valued attributes (`services`, `ports`) keep one fact per value.

## Recipes

A **recipe** is a procedure that can be repeated on another server: *Configure system proxy (Debian/Ubuntu)*, *Trust the proxy CA*, *Mount the backup share*. It has a name, what it achieves, where it applies (OS, kind of host), its **parameters** (`{{proxy_url}}`, `{{no_proxy}}`…), numbered **steps** with the exact commands and files, and how to **verify** the result.

- **Written while you work.** After doing a multi-step configuration with you that is likely to be repeated, or when you ask (*"save this as a recipe"*), the model saves it with `recipe_save`: host-specific values become parameters, failed attempts are left out.
- **Learned from the history.** The background extraction also writes a recipe when a conversation shows a configuration that was completed and verified.
- **Reused.** The recipes that match a request (by their name, goal and tags, in Italian or English) are listed to the model. When you ask *"configure the proxy on docker3"*, the model gets the recipe with `recipe_find`, fills the parameters from your request and the memory (asking you for the missing ones), runs and checks each step and adapts it to what it finds.
- **Improved.** If it had to deviate (another OS version, a different path), it saves the new version under the same name; the previous steps stay visible on the Memory page. A recipe written or edited by a person, or by the model during a chat, is never replaced by the background extraction.

Recipes never contain secrets: a password or a token is refused, use a parameter.

## Documents

**Documents** are reference texts the model can use: the **public certificate** of a proxy's CA (to trust it on a new host), a reference configuration file, a script. Each one can belong to an entity (`corp-proxy-ca.crt` of `corp-proxy`): the documents of the entities a request is about are listed to the model, which reads the content with `document_get` (for example to write the CA to `/usr/local/share/ca-certificates/` on the new host). They are saved by the model (`document_save`) or on the Memory page (also from a file), up to 256 KB each. **Private keys and credentials are refused.**

## Sharing and privacy

Facts are **shared** by all users. Anyone can mark a fact **🔒 private**: from then on only that user sees it (and the model sees it only in that user's chats). The extractor does not publish a fact again that someone made private. A fact edited by hand is never overwritten by the automatic extraction.

**Secrets are never stored**: the conversations are masked before the model reads them, and facts that look like passwords, tokens or keys are rejected. The model may remember *where* a secret is kept (`/root/.secrets/postgres.env`), never its value.

## The Memory page

- Status: facts and entities, how many chats have been read, the extraction queue, the model in use and the last error. **Read new messages** queues the chats with unread messages; **Re-read all history** reads every chat again from the start (facts are kept and refreshed).
- **Facts**: search, filter by kind and visibility, add a fact, edit or delete a fact, rename an entity, add aliases (other names the entity is known by, used to recognise it in requests), delete an entity with its facts.
- **Cleanup**: suggested fixes, applied one at a time or all together: facts marked 👎 wrong (delete, or *It's right* to give them to the model again), near-duplicates (the same value under two attribute names of the same entity, such as `ca_trust_debian_path` and `ca_trust_store_path_debian`: the one written by hand, or seen most, is kept), and general facts that are about a known host (its name in the attribute, `docker_01_os`, or a statement starting with it: moved to that host). Facts marked wrong show **👎 wrong**, facts not confirmed for a long time **⏳ old**.
- **Recipes** and **Documents**: search, read, write or edit, make private, delete; documents can be created from a file and downloaded.
- **Graph**: the entities and their relations. Each group of linked entities is drawn on its own and the groups are packed side by side. Zoom with the mouse wheel or **＋/－**, drag to move, **⤢ fit** shows everything again; **find an entity** centres the view on it. **Only linked entities** (on by default) hides the entities without relations, which are most of them in a large memory. Click an entity to see its facts.
- **⬇ Export** downloads the memory as a JSON file: every shared fact, recipe and document, your private ones, the entities with their aliases and which chats have already been read. **⬆ Import** merges such a file into the memory: entities are matched by name or alias, facts already known are left as they are, a recipe or document with the same name gets the imported version (the previous recipe steps are kept as its history), private items become private to the user who imports, secrets and private keys are refused as usual. Use it to move the memory to another installation (move the chats too, and they are not read again) or to keep a copy. To move *everything*, including the private facts of every user, copy `memory.db` from the data volume instead.

Every change is recorded in the [audit trail](audit.md) (category `memory`; the value of a private fact is not written there).

## Settings

In *Configuration › General* **Long-term memory** turns it on or off (`INFRACHAT_MEMORY`, default on). In *Configuration › Models* the **Memory** card chooses the provider and model that extract facts (`INFRACHAT_MEMORY_PROVIDER`, `INFRACHAT_MEMORY_MODEL`; empty = the chat provider and model) from the list of models the provider offers. Reading the whole history costs one model call per chat, more for long ones: a cheaper or local model is usually good enough.

The **similarity model** (optional, same card) is an embedding model on the memory provider (`INFRACHAT_MEMORY_EMBED_MODEL`, e.g. `nomic-embed-text` after `ollama pull nomic-embed-text`). With it, recipes and documents are also offered when they are close in meaning to the request (*"come compilo il progetto java"* → *Install Apache Maven*), above a similarity of `0.6` (`INFRACHAT_MEMORY_EMBED_MIN`). The vectors of recipes and documents are computed once and kept in `memory.db`; each request costs one embedding call. If the model fails, words are matched as without it.

With a **local Ollama** the extraction sends smaller pieces of conversation (`INFRACHAT_MEMORY_CHUNK`, default 8000 characters, so they fit Ollama's default 4096-token context), turns the model's "thinking" off, and waits while someone is chatting so it never slows the chat down. On a CPU-only machine a small model reads a chat in a few minutes: the first pass over a long history can take hours, in the background.

The memory is stored in `data/memory.db` (SQLite). Delete that file to start from scratch.
