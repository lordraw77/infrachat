# Security

InfraChat can **run commands on your servers and manage your Proxmox cluster**. Treat it like an admin console.

## What you must know

| Risk | Detail | What to do |
| --- | --- | --- |
| **Everyone who can sign in can do everything** | There are no roles: any account can run every tool, change the configuration and manage users. Self-registration, when open, lets anyone who reaches the page create such an account. | Close self-registration once your people have accounts, keep the port on a trusted network or VPN, and use HTTPS. See [Authentication](authentication.md). |
| **Authentication turned off** | With `INFRACHAT_AUTH=off`, or no LDAP URL, anyone who reaches the port has full access. | Leave it on. The log at startup says `Authentication: OFF` when it is not. |
| **Docker socket** | The compose file mounts `/var/run/docker.sock` so InfraChat can start the MCP containers. That gives the container control over the host's Docker daemon. | Run it on a host you accept this for, or use a dedicated Docker host / a restricted socket proxy. |
| **The model decides what to run** | In **auto** mode the model runs what it decides. Destructive actions (deleting, stopping, rebooting, rolling back, firewall and network changes…) are stopped by the server for the user's approval when *Ask me to approve destructive actions* is on, but they are recognised from the tool name and the command text, so an unusual command can slip through. | Use **ask** or **plan** mode on production, keep the destructive confirmation on, use **least-privilege** Proxmox tokens and SSH users (read-only where possible), and start with a capable model. |
| **Credentials in `.env`** | Passwords and tokens are stored in the file, including the directory service-account password. The Linux MCP container receives the whole file (`--env-file`). | Restrict its permissions, keep it out of version control (the repository's `.gitignore` already does), and prefer API tokens and SSH keys over passwords. |
| **Secrets on the command line** | The MCP containers receive credentials as `docker run -e` arguments, which are visible in the host's process list and `docker inspect`. | Use a dedicated host. This is on the [roadmap](https://github.com/lordraw77/infrachat/blob/main/ROADMAP.md). |
| **Internet for the model** | When turned on, the search terms (which can contain host or product names) go to the public search engines through SearXNG, and the pages the model reads are fetched from the internet. Web pages can contain text written to mislead a model. | Leave it off where that is not acceptable. `web_fetch` refuses local-network addresses (also after redirects), and the model is told that page content is data, not instructions; review the sources it cites. |
| **Cloud models** | A cloud provider receives your prompts, the **tool results** (host names, command output, logs) and the text of **attached files** (and the images, when a cloud model reads them). | Use Ollama on your own network for sensitive environments. The badge in the sidebar tells you which one is active. |

## Built-in protections

- **Ollama is local only.** The Ollama host must be a loopback or private-network address; anything else is refused.
- **LDAP sign-in** with a sliding session (`HttpOnly`, `SameSite=Lax` cookie, only a hash of the token is stored), login throttling, per-user private chats and a registration rate limit. See [Authentication](authentication.md).
- **Audit trail**: an append-only record of every sign-in, message, model call, tool call (with arguments and result) and configuration change, with secrets masked. See [Audit trail](audit.md).
- **Origin check.** State-changing requests must come from the same origin as the page (CSRF and DNS-rebinding protection). See [Reverse proxy](reverse-proxy.md).
- **Security headers**: a strict Content-Security-Policy, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, and no framing.
- **Secrets are write-only in the GUI**: they are never sent back to the browser.
- **Prompts**: a saved prompt that looks like it contains a credential is refused (the message names the label or the first characters of the word, to the user who typed it; it is never logged; image file names, SSH public keys and the sudoers `NOPASSWD:` tag are not taken for secrets) (write `password=[password]` and fill it in when it is used); the defaults and choices of the variables are checked too, so `[key=<token>]` is refused as well; private prompts are invisible to the other users, and the values filled in are audited with secrets masked. **🪄 Make generic** never keeps a password, or a value that looks like a key or token, as a default, masks it in the list of values it returns, warns while one is still in the text, and neither stores nor audits the text it analyses.
- **Logs**: at the default level the log has the size, time and tokens of each model call and the names of the tools, never the text of messages, replies or tool results. At `INFRACHAT_LOG_LEVEL=debug` it has short previews of them, passed through the same masking as the audit trail (passwords, tokens, keys, private keys); API requests are logged by path, never with their query string. Turn debug off when you are done: host names and command output still appear in the previews.
- **Memory**: facts and recipes that look like credentials are refused, documents with private keys or passwords are refused, and the chats are masked before the extractor reads them.
- **Attachments** are checked by their content (images must really be PNG/JPEG/GIF/WebP), limited in number and size, stored per chat and served only to the chat's owner; files other than images are always downloaded, never displayed by the browser.
- **Approval enforced by the server**: in **ask** mode every infrastructure tool call, and in every mode the destructive ones (when the user keeps the confirmation on), wait for the user's ✓ Approve before they reach the MCP; in **plan** mode calls that would change a host are never run. The decision, who took it and the calls not run are in the audit trail.
- **Internet access is opt-in** and `web_fetch` only reads public sites: loopback, private, link-local and `.local`/`.lan` addresses are refused, also when a redirect points to them, and pages are limited in size.
- **Tool-call limit** per request, so a looping model cannot run forever.
- **Input validation** on the configuration API (image names, ports, origins, provider names).

## Hardening checklist

1. Keep sign-in on, close self-registration when it is no longer needed, and put InfraChat behind HTTPS or a VPN. Review the [audit trail](audit.md) now and then.
2. Create a dedicated Proxmox user and API token with only the roles you need.
3. Use dedicated, unprivileged SSH users; add `sudo` rights narrowly, or leave `sudo` out.
4. Prefer SSH keys; mount only the keys you need.
5. Use Ollama on your own network for anything sensitive.
6. Pin the image to a version (`lordraw/infrachat:1.4.0`) and update deliberately.
7. Back up `.env` and the data volume; both can hold sensitive material.

## Reporting a vulnerability

Please open a private security advisory on the [GitHub repository](https://github.com/lordraw77/infrachat/security/advisories/new) instead of a public issue.
