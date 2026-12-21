# Development and releases

## Repository layout

```
server.py, mcp_agent.py, config_store.py   backend (API, agent core, .env editing)
directory.py, store.py, cache.py           LDAP users, SQLite sessions + audit trail, memory/Redis cache
frontend/                                  Angular app
tests/                                     pytest suite
docs/                                      this documentation (single source for the site and the wiki)
scripts/                                   demo server, screenshots, site and wiki tooling
.github/workflows/                         CI, release, Pages and wiki sync
VERSION, CHANGELOG.md                      release version and history
```

## Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cd frontend && npm ci && npx ng build && cd ..
python3 server.py --provider ollama --debug
```

For live frontend development run `npm start` in `frontend/` (it proxies `/api` to the backend).

## Tests

```bash
python3 -m pytest
```

The suite needs neither Docker nor an LLM: MCP servers and models are faked. It covers authentication, sessions, private chats, user management and the audit trail (with a fake directory), the MCP client (crashed processes), the tool registry (concurrent restarts, automatic restart), the router, `.env` quoting, the origin guard, the settings API, the tool-call limit, **Stop**, the token-stream assembler, and the prompt library (the `[variable]` parser and its false positives, rendering, the API, the generator with a fake model, and 🪄 make generic: the values of a VM request, passwords never kept as defaults nor returned, code and derived sizes left alone, the user's choices and stable ids (booleans only), different passwords of one user, `/31` and `/32` addresses, SSH servers given by address, picked values that would cover code or variables, values that look like secrets (but not image file names, SSH public keys nor the sudoers `NOPASSWD:` tag, and the message naming what looked like one), and a time bound on texts made of blank lines), the brackets of pasted log lines, a variable kept as text (`\[name]`), the generator streamed to the page (steps, tokens, errors), and the model-call log (`llmlog`: info lines without content, masked previews at debug, errors, streams logged when they end, embeddings, the log-level setting and the API request lines without query string).

## Screenshots of the documentation

The images in `docs/assets/screenshots/` are generated against a demo server with **fake data** (no real hosts, no real credentials, simulated model and MCPs), so they can be refreshed whenever the UI changes:

```bash
cd frontend && npx ng build && cd ..
python3 scripts/demo_server.py --port 8799 &      # sign in as alice / demo-password
NODE_PATH=$(npm root -g) node scripts/screenshots.mjs     # needs Playwright + Chromium
kill %1
```

## Demo GIF

`docs/assets/demo.gif`, at the top of the README and of the site, is recorded against a **live** instance with
`scripts/record_demo.mjs` (Playwright) and assembled with `scripts/make_gif.py` (Pillow). Hosts, IPs, tool results and
LLM account details are blurred while recording. See [demo-recording.md](https://github.com/lordraw77/infrachat/blob/main/docs/demo-recording.md)
for the commands, the options and the checks to do before publishing.

## Documentation, site and wiki

The pages in `docs/` are the single source:

- **GitHub Pages** is built by `scripts/build_site.py` (Markdown to static HTML, light and dark) and deployed by the *Pages* workflow on every change to `docs/`. Preview locally with `python3 scripts/build_site.py && python3 -m http.server -d _site`.
- **The wiki** is synchronized from the same files by `scripts/sync_wiki.py` (the *Wiki* workflow), with links and image paths rewritten for the wiki. Edit the files in `docs/`, **not** the wiki: the next sync overwrites it.
- The **Docker Hub overview** is `docs/dockerhub.md`, pushed by `scripts/update_dockerhub_overview.py` on every release.

Write links between pages as `other-page.md` and images as `assets/...`; the tooling rewrites them for each target.

## Continuous integration

| Workflow | Runs on | Does |
| --- | --- | --- |
| **CI** | push to `main`, pull requests | tests, frontend build, docs build, a single-arch Docker build |
| **Release** | tag `vX.Y.Z` | tests, builds and pushes the **multi-architecture** image (`linux/amd64`, `linux/arm64`) to Docker Hub, updates the Docker Hub overview, creates the GitHub Release |
| **Pages** | changes to `docs/` | builds and deploys the site |
| **Wiki** | changes to `docs/` | syncs the wiki |

Required repository settings: the variable `DOCKERHUB_USERNAME` and the secret `DOCKERHUB_TOKEN` (a Docker Hub access token with read/write/delete permission on the repository), and *Pages > Source: GitHub Actions*.

## Cutting a release

1. Update `VERSION` (semantic versioning) and add the changes to `CHANGELOG.md` under a heading `## [X.Y.Z] - YYYY-MM-DD`.
2. Commit and push to `main`; wait for CI.
3. Tag and push:

   ```bash
   git tag -a vX.Y.Z -m "InfraChat X.Y.Z" && git push origin vX.Y.Z
   ```

4. The Release workflow publishes the image (`X.Y.Z`, `X.Y`, `X`, `latest`), refreshes the Docker Hub overview and creates the GitHub Release with the changelog section as its notes. It refuses to run if the tag does not match `VERSION`.

To publish by hand: `docker buildx build --platform linux/amd64,linux/arm64 --build-arg VERSION=$(cat VERSION) -t lordraw/infrachat:$(cat VERSION) -t lordraw/infrachat:latest --push .`

## Conventions

- Code, comments, UI text and documentation are in **English**.
- The frontend and the API are versioned together; the version is shown in the sidebar and returned by `/api/status`.
- Before a release, check that the image contains no `.env` or local files (`.dockerignore` excludes them).
