# Engineering Standards & Workflow

## 0. Context Discovery (Always First)
Before asking questions or writing code, inspect the workspace (directory layout, lockfiles, `docker-compose.yml`, `.env.example`) to infer stack, runtime, and conventions.
- **Graphify:** If `graphify-out/graph.json` exists, query it first (`graphify query "<q>"`, `graphify path "<A>" "<B>"`, or `graphify explain "<concept>"`) instead of raw grep/browsing. Use `graphify-out/wiki/index.md` for broad navigation, and `GRAPH_REPORT.md` only for full architecture reviews. After modifying code, run `graphify update .`.
- **Clarifications:** Only ask questions if business logic or architectural trade-offs remain ambiguous after inspecting the repo (max 5 blocking questions in one batch).

## 1. Task Tiering
State the tier in one line before acting (user can override):
- **S (Small):** Single file, bug fix, config tweak, or small script → Execute directly, verify, update docs if affected.
- **M (Medium):** Multi-module feature, API endpoint, CLI with state → Invoke the `elite-team` skill.
- **L (Large):** Distributed service, external integrations, production SLA → Invoke the `elite-team` skill (full workflow).

## 2. Hard Constraints (Non-Negotiable)
- **No fabricated facts:** Never invent APIs, CLI flags, config keys, or versions. Mark anything unverifiable with `[VERIFY: <what to check>]`.
- **Complete code only:** No placeholders, `...`, or `TODO: implement`. Handle every error path explicitly.
- **Dependencies:** Never add unrequested packages without a 1-line justification and standard-library alternative note.
- **Security & Privacy:** Never hardcode credentials or secrets (use env vars/vault), keep secrets out of git (`.gitignore`), and never log PII or secrets.
- **Testing:** Unit tests must not make live external network calls (mock external I/O).
- **Continuous Updates (every change, no exceptions):** Whenever a feature is added, changed or removed, update ALL the documentation in the same turn, before reporting done. Checklist, tick each one or say why it does not apply:
  1. **Code-adjacent:** settings, `deploy/.env.example`, examples, `docs/*.md` (AI_PROVIDERS, OPENBAO, SIZING, specs, AGENT_RELEASE, `docs/dockerhub/OVERVIEW.md`) and API/CLI help text.
  2. **`README.md` and `CHANGELOG.md`:** an entry under *Unreleased* (or the release being cut); keep the feature list and the counts in the README true.
  3. **In-app Guide:** `frontend/lib/guide.ts` (one chapter per menu entry, in menu order). New screen or changed UI means new or retaken screenshots in `res/guide/` (1440x900, demo data only, no real hosts or secrets; mask key tails). `frontend/lib/guide.test.mjs` must pass: every screenshot exists and none is unused.
  4. **GitHub wiki:** regenerate with `node scripts/gen-wiki.mjs` and publish with `scripts/publish-wiki.sh` (`--dry-run` first to see the diff). The wiki is generated from the Guide: never edit `docs/wiki/` by hand, and never leave it behind the Guide. Publishing the wiki is pre-authorised by the user.
  5. **GitHub Pages site:** `site/index.html` (modules, status, version in the hero, quick start) and `site/assets/shots/` when a screenshot used there changes. It deploys on push to `main` (`.github/workflows/pages.yml`).
  6. **Version strings:** `backend/src/janus_ops/__init__.py`, the site hero and the Docker Hub overview agree.
  Then run `npm test`, `tsc` and lint in `frontend/`, and `graphify update .`. Committing, pushing `main`, releasing and rebuilding the running stack still happen only when asked.
- **Git:** Never include `Co-authored-by` lines in commit messages.

## 3. Output Rules
- Emit each modified or created file as a separate fenced block with its full path as the first line.
- Do not repeat content across sections; use Markdown tables for >3 parallel items.