<p align="center"><img src="assets/logo-256.png" alt="InfraChat logo" width="128"></p>

# InfraChat

**Manage your infrastructure by chatting with it.** InfraChat is a web UI (Angular + FastAPI) in front of an LLM agent that talks to your **Proxmox** cluster and to your **Linux servers over SSH** through [MCP](https://modelcontextprotocol.io) servers.

![InfraChat demo: a request routed to Proxmox and Linux, live tool calls, the answer, the audit trail and the configuration page](assets/demo.gif)

You ask in plain language ("which VMs are stopped?", "check the disk of docker-01 and list its containers", "snapshot VM 105 before the upgrade"). InfraChat picks the right tools, runs them, and shows both the answer and every tool call it made.

## What you get

- **Natural-language operations** on Proxmox (VMs, containers, storage, backups, snapshots, cluster) and on several Linux hosts (commands, files, services, packages, Docker, logs).
- **Live answers**: the reply is streamed token by token, tool calls appear as they run, and a **Stop** button interrupts even a slow model or tool.
- **Your choice of model**: local [Ollama](https://ollama.com) (restricted to loopback and private networks), NVIDIA's cloud API, any other OpenAI-compatible provider (OpenRouter, Groq, Gemini, Cerebras, Mistral, LM Studio, ...).
- **A smart router** that exposes only the tools a request needs (Proxmox, Linux, or both), keeping prompts small.
- **Everything configurable from the GUI**: providers, Proxmox credentials, SSH servers, limits. Changes are written to `.env`.
- **Files and images**: attach logs, configs, PDF, Word files and screenshots to a message. See [User guide](user-guide.md#attaching-files-and-images).
- **Long-term memory**: IPs, DNS, proxies, roles and services learned from the conversations (old ones included) and given to the model when a request mentions them, plus **recipes** the model writes and replays on other servers and reference **documents** such as a proxy's CA. See [Memory](memory.md).
- **Prompt library**: requests you send often, with `[variables]` (required or optional, numbers, choices, SSH servers) filled in from a form; recalled with `/` in the chat, saved from a message, written by the model from a description, or made generic from a request that worked for one host (🪄, without the model). See [Prompts](prompts.md).
- **Safety nets**: a cap on tool-call rounds per request, automatic restart of crashed MCP servers, a CSRF / DNS-rebinding guard.
- **Light and dark themes**, chat history with search, copy as markdown, multi-architecture Docker image (`amd64`, `arm64`).

## How it works

```
Browser (Angular)  ->  FastAPI server  ->  agent (router + LLM loop)
                                              |- Proxmox MCP  (docker run -i)
                                              '- Linux SSH MCP (docker run -i)
```

Read [Architecture](architecture.md) for the details.

## Where to go next

| I want to... | Read |
| --- | --- |
| Install it | [Getting started](getting-started.md) |
| Learn the interface | [User guide](user-guide.md) |
| Tune settings and environment variables | [Configuration](configuration.md) |
| Put it behind nginx, Caddy or Traefik | [Reverse proxy](reverse-proxy.md) |
| Set up sign-in, accounts and the user list | [Authentication and users](authentication.md) |
| See who did what | [Audit trail](audit.md) |
| Understand the risks before exposing it | [Security](security.md) |
| Fix a problem | [Troubleshooting](troubleshooting.md) |
| Hack on it or cut a release | [Development](development.md) |
| See what changed | [Changelog](changelog.md) |

> **Security first.** InfraChat can run commands on your servers. Users sign in with an LDAP account ([Authentication](authentication.md)) and everything they do is recorded in the [audit trail](audit.md). Keep it on a trusted network, and read [Security](security.md).
