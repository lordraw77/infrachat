# Security

InfraChat can **run commands on your servers and manage your Proxmox cluster**. Treat it like an admin console.

## What you must know

| Risk | Detail | What to do |
| --- | --- | --- |
| **No authentication** | Anyone who can reach the port can use every tool. | Do not expose it to the internet. Bind it to a trusted network, or put it behind a reverse proxy that authenticates users (basic auth, OIDC, VPN). |
| **Docker socket** | The compose file mounts `/var/run/docker.sock` so InfraChat can start the MCP containers. That gives the container control over the host's Docker daemon. | Run it on a host you accept this for, or use a dedicated Docker host / a restricted socket proxy. |
| **The model decides what to run** | The agent is told to ask before destructive operations, but that is a prompt, not a barrier. A model can ignore it. | Use **least-privilege** Proxmox tokens and SSH users, read-only where possible, and review tool calls. Start with a capable model. |
| **Credentials in `.env`** | Passwords and tokens are stored in the file. | Restrict its permissions, keep it out of version control (the repository's `.gitignore` already does), and prefer API tokens and SSH keys over passwords. |
| **Secrets on the command line** | The MCP containers receive credentials as `docker run -e` arguments, which are visible in the host's process list and `docker inspect`. | Use a dedicated host. This is on the [roadmap](https://github.com/lordraw77/infrachat/blob/main/ROADMAP.md). |
| **Cloud models** | A cloud provider receives your prompts and the **tool results** (host names, command output, logs). | Use Ollama on your own network for sensitive environments. The badge in the sidebar tells you which one is active. |

## Built-in protections

- **Ollama is local only.** The Ollama host must be a loopback or private-network address; anything else is refused.
- **Origin check.** State-changing requests must come from the same origin as the page (CSRF and DNS-rebinding protection). See [Reverse proxy](reverse-proxy.md).
- **Security headers**: a strict Content-Security-Policy, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, and no framing.
- **Secrets are write-only in the GUI**: they are never sent back to the browser.
- **Tool-call limit** per request, so a looping model cannot run forever.
- **Input validation** on the configuration API (image names, ports, origins, provider names).

## Hardening checklist

1. Put InfraChat behind an authenticating reverse proxy or VPN.
2. Create a dedicated Proxmox user and API token with only the roles you need.
3. Use dedicated, unprivileged SSH users; add `sudo` rights narrowly, or leave `sudo` out.
4. Prefer SSH keys; mount only the keys you need.
5. Use Ollama on your own network for anything sensitive.
6. Pin the image to a version (`lordraw/infrachat:1.1.0`) and update deliberately.
7. Back up `.env` and the data volume; both can hold sensitive material.

## Reporting a vulnerability

Please open a private security advisory on the [GitHub repository](https://github.com/lordraw77/infrachat/security/advisories/new) instead of a public issue.
