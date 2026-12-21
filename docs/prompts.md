# Prompts

The **📚 Prompts** library keeps the requests you send often, with **[variables]** you fill in each time you use them: *Do a health check of [hosts+:@server]*, *Show the log of [service] on [host:@server] for the last [minutes:number=60] minutes*. Recall one in the chat with **/** or the **📚** button, fill in the form, send.

![The prompt library](assets/screenshots/prompts.png)

## Writing a prompt

A prompt is plain text. Every `[name]` in it is a variable; what follows the name says whether it is required, what kind of value it takes and its default:

| Write | Means | Required? |
| --- | --- | --- |
| `[host]` | free text | **yes** |
| `[service?]` | free text | no |
| `[port=5432]` | free text with a default | no (5432) |
| `[hours:number]` | a number | yes |
| `[distro:debian\|rhel\|ubuntu]` | one of the choices (a menu) | yes |
| `[distro:debian\|rhel=debian]` | a choice with a default | no |
| `[host:@server]` | one of the SSH servers configured in InfraChat (a menu) | yes |
| `[hosts+:@server]` | several of them (checkboxes), written as `web-01, db-01` | yes |
| `[vm?:@vm]` | a Proxmox VM or container (the ones the memory knows are suggested) | no |
| `\[text]` | not a variable: written as `[text]` | — |

The full form is `[name?+:type=default]`, in this order. A variable is **required** unless it has `?` or a default.

- **The same name is the same variable**: write the definition once (`[host:@server]`) and `[host]` wherever the value is repeated. Two different definitions of one name are an error.
- **An empty optional variable disappears, with its line** when every variable on the line is empty. Put optional parts on a line of their own: `Only the service: [service?]` is left out when no service is given.
- **What is not a variable.** Brackets in `inline code` and code blocks, markdown links (`[docs](https://…)`), checkboxes (`- [x]`), shell tests (`[ -f /etc/hosts ]`, `[[ -d /opt ]]`), array indexes (`arr[0]`, `${a[i]}`), prose with spaces (`[see below]`, `[note: …]`) and **lines of a pasted log** — a line that starts with a timestamp (`Dec 21 09:54:48 …`, `2026-12-21 09:54:48 …`, `09:54:48 …`) or with `host process[pid]:` — are left as they are, so `… port 42558 [preauth]` or `[WARNING]` in a log is text.
- **Names** start with a letter and may contain letters, digits, `_`, `.` and `-`.
- **No secrets in a prompt**: a text such as `password=hunter22`, or a long random-looking word (a token, a key), is refused, and the message says what looked like one (`“password: …”`, or the first characters of the word). Write `password=[password]` and fill it in when you use the prompt. Image and package file names (`CentOS-Stream-GenericCloud-10-20251020.0.x86_64.qcow2`) SSH **public** keys (`ssh-ed25519 AAAA…`) and sudoers rules (`ALL=(ALL) NOPASSWD:ALL`) are not secrets and are accepted.

## The editor

**＋ New prompt**, or ✎ on a prompt, opens the editor: name, tags, the **mode** the prompt is sent in (plan, auto, ask, or the mode selected in the chat), private or shared, a description, and the text.

![Editing a prompt](assets/screenshots/prompt-editor.png)

While you type, the server reads the text and the editor shows:

- the **errors**, with their line (*unknown type 'zzz'*, *'x' is defined differently on line 1*, *write the type before the default: [hours:number=2]*); a prompt with errors cannot be saved;
- the **warnings**: brackets that look like a variable but are kept as text;
- the **variables** found, in order, with ● required / ○ optional, their kind and default. Give each one a **label** (shown in the form instead of the name) and a **help** text. The label and help follow the variable when you change the text; the rest always comes from the text.

**✨ turn values into variables** asks the chat model to rewrite the text with variables in place of the concrete values (hosts, services, paths, numbers): useful to turn a request that worked into a template. Check the result before saving. **🪄 make generic** does the same without the model (see below).

While the model writes (✨ turn values into variables, ✨ Generate) a box shows **what it is doing**: the provider and model, the time elapsed, each step (*asking the model*, *the reply is not a template: asking again*, *template received: 3 variables, 1 syntax error*, *asking to fix the syntax*) and the text as the model writes it. Before the first words it says it is waiting: a local model on CPU, or one that thinks before answering, can take minutes. **■ stop** stops the model call and leaves the text unchanged.

![The model writing a prompt](assets/screenshots/prompt-generating.png)

## Making a request generic

**🪄 Make generic** on the 📚 page (or **🪄 make generic** in the editor) turns a request written for one host into a template for any host, **without the model**: it works with every model, a local one too, and takes no time. Paste the request — *create a VM on node pve-02 named web-07, 8 GB of RAM, IP 192.168.10.17/24, user admin / password…* — and InfraChat finds its concrete values:

| Found | Becomes |
| --- | --- |
| a value after a label on its own line: `- Node: pve-02`, `- Tags: web` | `[node=pve-02]`, `[tags=web]` (the name comes from the label, Italian or English) |
| host name, IP address, MAC address | `[hostname]`, `[ip]`, `[mac]`: **required**, asked every time |
| `192.168.10.17/24` | `[ip]/[prefix:number=24]`; a network (`10.10.0.0/21`) becomes `[network=…]`; a `/31` or `/32` is an address, not a network |
| gateway, DNS | `[gateway=…]`, `[dns=…]` |
| sizes and cores: `8 GB`, `50G`, `400gb`, `16 cores` | `[ram_gb:number=8]`, `[disk_gb:number=50]`, `[extra_disk_gb:number=400]`, `[cores:number=16]` (the unit stays in the text: `[disk_gb]G`) |
| `user / password` lines in a list about users | `[user=admin] / [user_password]`; `root` stays as it is, `root / …` gives `[root_password]` (a different password on another line gives `[root_password2]`). A `password: …`, `passphrase: …` or `token=…` becomes a variable too, and so does any value that looks like a key or token. **A password is never kept as a default** and is masked in the list |
| storage, bridge (`vmbr1v50`), image files (`.qcow2`, `.iso`, `.img`…), one of the SSH servers configured in InfraChat (by name or by address) | `[storage=…]`, `[bridge=…]`, `[image=…]`, `[host:@server=…]` |

The same value written again further down becomes the same variable (`[hostname]`, `[user]`, `[disk_gb]G`). Code (`inline` and blocks) and the brackets already in the text are not touched; *yes*, *no*, `root`, `localhost` are not values. A size written twice in two units (*64 GB (65536 MB)*) is found but left as text, with a note: say in the prompt to convert it.

![Making a request generic](assets/screenshots/prompt-generic.png)

The list shows every value found, with its line and how it was recognised. For each one:

- **use**: untick it to leave the value in the text;
- **variable**: rename it (a letter, then letters, digits, `_ . -`; a name already used is refused with a note);
- **default**: *kept* — the value is the default, so the variable is optional and a template for the same network needs only what changes; *asked* — the variable is required. Host names, addresses and passwords start as *asked*.

A value that was not found (*16*, a service name) is added with **＋ make it a variable**: every occurrence becomes a variable (an occurrence that would cover code or an existing variable is skipped). The **preview** shows the prompt that will be saved, with the variables highlighted, its errors and warnings — a warning says when a password is still in the text: tick it again before saving. Give it a name, tags and a mode, then **✓ Accept and save**; **✎ open in editor** opens the result in the editor to add labels and help first. Opened from the editor, the prompt being edited is the one saved, with the labels and help already typed there. If the last analysis failed, nothing is saved: the message says why.

The text you paste is sent to InfraChat only to be analysed: it is neither stored nor written in the audit trail (the saved prompt is, as every prompt). Remove the instructions that are about the conversion itself (*"turn these values into variables"*) before saving.

## Using a prompt

- In the chat, type **/** at the start of the message and some words of the name, tags or text (`/disk`); **↑ ↓** choose, **Enter** uses, **Esc** closes. The **📚** button next to 📎 opens the same list.
- On the 📚 page, **▶ use**.

![Recalling a prompt with /](assets/screenshots/prompt-palette.png)

A form opens above the message box with the variables of the prompt, already known: required ones marked ●, defaults filled in, a menu of the SSH servers for `@server`, checkboxes for `+`. **Send** is enabled when every required variable has a value; the **preview** shows the text as it will be sent. **Ctrl+Enter** sends, **Esc** closes, **✎ edit before sending** puts the filled text in the message box to change it first.

![Filling in a prompt](assets/screenshots/prompt-fill.png)

The server fills in the text and checks the values: a number must be a number, a choice one of the choices, an `@server` one of the configured servers (by name or address). A prompt with a mode (e.g. *plan*) is sent in that mode for that request only; the mode you selected in the chat stays as it was.

**A message you type with [variables].** When you send a message that contains variables, the same form opens. If a bracket was not meant as a variable, **✕ not a variable** next to its field keeps it as text (it is written `\[name]`, and sent as `[name]`): the form keeps the other variables, and when none is left the message is sent as you wrote it. **send as typed** sends the whole message unchanged at once; **📚 save as prompt** keeps it in the library.

**From the chat to the library.** Every message you sent has **📚 save as prompt** under it: the editor opens with its text.

## Generating a prompt

**✨ Generate** on the 📚 page: describe what you need (*"check that the backups of a VM are recent and the backup storage is not full"*) and the chat model writes the prompt, with its variables, name, tags and mode. It is not saved: the editor opens with it so you can check and change it. The model is given the variable syntax and the names of the SSH servers (so it uses `@server` rather than writing a server name in the text), writes in the language of your description and suggests *plan* for read-only checks, *ask* for changes. If it gets the syntax wrong it is asked once to fix it; what is still wrong is shown in the editor.

## Examples

**＋ Examples** adds six shared prompts to start from: *Health check*, *Pending updates*, *Service logs*, *Certificate expiry*, *Proxmox backup status* (plan mode) and *Restart a service* (ask mode). Only the ones that are not in the library yet are added, so an example you deleted comes back only when you ask.

## Sharing, export and import

A new prompt is **🔒 private** (only you see it); 🌐 shares it with everyone. As for recipes, everybody who can sign in can edit or delete a shared prompt. A name is unique among the shared prompts and among each user's private ones. Without sign-in (`INFRACHAT_AUTH=off`) every prompt is shared.

**⬇ Export** downloads the prompts you can see as JSON; **⬆ Import** adds the prompts of such a file (the variables are read again from each text; a prompt whose name is already used in the same place is skipped, with the reason).

Every change, use, generation, export and import is in the [audit trail](audit.md) (category `prompt`).
