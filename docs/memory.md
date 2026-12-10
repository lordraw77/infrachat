# Memory

InfraChat remembers what it learns about your infrastructure: IP addresses, DNS servers, proxies, gateways, operating systems, the role of each host, which services run where, config file locations, conventions you stated. The next time a request mentions a host, the model already knows these facts and does not have to discover them again.

## How it learns

- **From the history.** At start-up, and every time an answer ends, a model reads the conversations (or the part of them not read yet) and extracts the durable facts. Transient state (load, free memory or disk space, running processes), log content and guesses are left out. Different spellings of an attribute are stored under one name (`ip_address` → `ip`, `vm_id` → `vmid`…), and if the model does not answer in JSON it is asked once more before the chat is marked as failed. The first start after an upgrade reads the whole existing history in the background.
- **During the chat.** The model has a `memory_save` tool: when it discovers a fact or you correct one ("the proxy is now proxy2.lan:3128"), it records it at once. `memory_search` looks up facts that were not put in the prompt, `memory_forget` deletes a wrong one.
- **By hand**, from the **🧠 Memory** page.

## How it is used

For each request, InfraChat adds to the system prompt the general facts (the entity `infrastructure`: DNS, proxy, domain, conventions) and the facts of every entity the request names (by name, alias, or a value such as its IP), plus their direct neighbours in the graph. At most 60 facts are added. The chat shows a line `🧠 N facts from memory` when that happens. The model is told that facts can be outdated and must be verified before changing anything.

How much is given is set in *Configuration › General*: at most 60 facts and 6000 characters by default (`INFRACHAT_MEMORY_FACTS`, `INFRACHAT_MEMORY_CHARS`). When more facts are relevant, the general ones and the entities named in the request come first; raise the limits for a large infrastructure and a model with a big context, keep them low with small local models.

In the chat, the line **🧠 N facts from memory** under your question opens to show exactly which facts were given to the model for that request.

## Entities, facts and the graph

An **entity** is anything facts are about: a host, a VM, a container, a service, a network, a storage, a cluster, a site. A **fact** is `entity · attribute = value` with a one-sentence statement, for example `docker-01 · http_proxy = http://proxy.lan:3128`. When the value is another entity (`vm-105 · node = pve2`) the fact is also an edge of the **graph** shown on the Memory page.

A single-valued attribute (`ip`, `os`, `dns_servers`) has one value: a new value replaces the old one, which stays visible as *was …*. Multi-valued attributes (`services`, `ports`) keep one fact per value.

## Sharing and privacy

Facts are **shared** by all users. Anyone can mark a fact **🔒 private**: from then on only that user sees it (and the model sees it only in that user's chats). The extractor does not publish a fact again that someone made private. A fact edited by hand is never overwritten by the automatic extraction.

**Secrets are never stored**: the conversations are masked before the model reads them, and facts that look like passwords, tokens or keys are rejected. The model may remember *where* a secret is kept (`/root/.secrets/postgres.env`), never its value.

## The Memory page

- Status: facts and entities, how many chats have been read, the extraction queue, the model in use and the last error. **Read new messages** queues the chats with unread messages; **Re-read all history** reads every chat again from the start (facts are kept and refreshed).
- **Facts**: search, filter by kind and visibility, add a fact, edit or delete a fact, rename an entity, add aliases (other names the entity is known by, used to recognise it in requests), delete an entity with its facts.
- **Graph**: the entities and their relations. Each group of linked entities is drawn on its own and the groups are packed side by side. Zoom with the mouse wheel or **＋/－**, drag to move, **⤢ fit** shows everything again; **find an entity** centres the view on it. **Only linked entities** (on by default) hides the entities without relations, which are most of them in a large memory. Click an entity to see its facts.
- **⬇ Export** downloads the memory as a JSON file: every shared fact, your private facts, the entities with their aliases and which chats have already been read. **⬆ Import** merges such a file into the memory: entities are matched by name or alias, facts already known are left as they are, private facts become private to the user who imports, secrets are refused as usual. Use it to move the memory to another installation (move the chats too, and they are not read again) or to keep a copy. To move *everything*, including the private facts of every user, copy `memory.db` from the data volume instead.

Every change is recorded in the [audit trail](audit.md) (category `memory`; the value of a private fact is not written there).

## Settings

In *Configuration › General* **Long-term memory** turns it on or off (`INFRACHAT_MEMORY`, default on). In *Configuration › Models* the **Memory** card chooses the provider and model that extract facts (`INFRACHAT_MEMORY_PROVIDER`, `INFRACHAT_MEMORY_MODEL`; empty = the chat provider and model) from the list of models the provider offers. Reading the whole history costs one model call per chat, more for long ones: a cheaper or local model is usually good enough.

With a **local Ollama** the extraction sends smaller pieces of conversation (`INFRACHAT_MEMORY_CHUNK`, default 8000 characters, so they fit Ollama's default 4096-token context), turns the model's "thinking" off, and waits while someone is chatting so it never slows the chat down. On a CPU-only machine a small model reads a chat in a few minutes: the first pass over a long history can take hours, in the background.

The memory is stored in `data/memory.db` (SQLite). Delete that file to start from scratch.
