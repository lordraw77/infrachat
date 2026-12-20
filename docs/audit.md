# Audit trail

InfraChat keeps one **central, append-only history** of everything that happens: who signed in, what they asked, what the model did, every tool call with its arguments and result, and every configuration change. Any signed-in user can read it from the **Audit trail** page.

![The audit trail](assets/screenshots/audit.png)

## What is recorded

| Category | Actions | Details stored |
| --- | --- | --- |
| `auth` | `login`, `logout`, `register` | user, address, browser; failed and blocked attempts with the reason |
| `user` | `create`, `update`, `delete`, `password-change`, `password-reset`, `profile` | who did it to whom; sessions closed |
| `chat` | `message`, `attachment`, `route`, `answer`, `turn`, `stopped`, `error`, `open`, `delete`, `stop`, `adopt-legacy`, `report`, `approval.request`, `approval` | the full text of your message and of the answer (up to 4000 characters) and the mode of the request (`plan`, `auto`, `ask`), how the request was routed, total time and tokens; for an approval, the action waiting (tool, arguments, hosts, destructive or not) and the decision (`approve`, `approve_all`, `deny`) with who took it |
| `prefs` | `change` | a user's preferences that changed (confirmation of destructive actions, notifications), old and new value |
| `llm` | `completion` | provider, model, round, prompt/completion tokens, duration, number of tool calls |
| `tool` | one entry per tool name | **arguments**, the **result** (up to 4000 characters), success or error, duration, the **hosts** it acted on (used by the 🖥 Hosts page); status `blocked` when it was not run (plan mode, denied) |
| `config` | `change`, `provider`, `model`, `mcp.restart`, `rejected` | every `.env` variable that changed, with old and new value |
| `memory` | `fact.add`, `fact.edit`, `fact.delete`, `fact.move`, `fact.dispute`, `fact.confirm`, `entity.edit`, `entity.delete`, `recipe.add`, `recipe.edit`, `recipe.delete`, `document.add`, `document.edit`, `document.delete`, `rescan`, `export`, `import` | the fact (the value only for shared facts), the recipe or document name and id, counts for export/import |
| `prompt` | `add`, `edit`, `delete`, `use`, `generate`, `examples`, `export`, `import` | the prompt name and id, its variables, what changed; for `use` the values filled in (secrets masked); for `generate` the model, the attempts and whether it came from a description or a chat message |
| `audit` | `export` | which filters were exported |
| `system` | `start` | version, provider, model, MCPs, whether authentication is on |

Every entry also has: time (UTC in the database), user, **client address**, **browser**, a short **session id**, the **chat id** and a status (`ok`, `error`, `failed`, `blocked`, `stopped`).

## Secrets

Values of fields that look like secrets (`password`, `secret`, `token`, `api key`, `authorization`, `sudo`...) are replaced with `••••••••` before they are stored, in tool arguments and in configuration changes (for a secret the entry only says it was set, changed or removed). Text such as `password: abc` in a tool result and private key blocks are masked too. This is a best effort on free text: assume that command output may still contain sensitive data and restrict who can sign in.

## The page

- **Search** across user, action, target and details; filter by user, category, action, status and time range.
- **Timeline** grouped by day; click an entry to see the address, browser, session, chat and the full details as JSON. *Show only this chat* follows one conversation.
- **Live (5 s)** keeps the list up to date while you watch.
- **Export CSV / JSON** downloads everything that matches the current filters. Exports are themselves audited.

## Guarantees and limits

- The history is stored in SQLite (`infrachat.db` in the data volume) and the `audit` table **rejects updates and deletes** at the database level, so the application cannot rewrite it. Someone with access to the volume can of course still change the file: back it up and restrict access to the host.
- There is no automatic pruning: the table grows with use. Chat text and tool results are the bulk of it.
- Reading the audit trail is open to every signed-in user, like everything else.

```bash
# the file can also be queried directly
docker compose exec infrachat python3 -c "import sqlite3;db=sqlite3.connect('/app/data/infrachat.db');\
[print(r) for r in db.execute(\"select datetime(ts,'unixepoch'),user,category,action,target,status from audit order by id desc limit 20\")]"
```
