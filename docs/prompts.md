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
- **What is not a variable.** Brackets in `inline code` and code blocks, markdown links (`[docs](https://…)`), checkboxes (`- [x]`), shell tests (`[ -f /etc/hosts ]`, `[[ -d /opt ]]`), array indexes (`arr[0]`, `${a[i]}`) and prose with spaces (`[see below]`, `[note: …]`) are left as they are.
- **Names** start with a letter and may contain letters, digits, `_`, `.` and `-`.
- **No secrets in a prompt**: a text such as `password=hunter22` is refused. Write `password=[password]` and fill it in when you use the prompt.

## The editor

**＋ New prompt**, or ✎ on a prompt, opens the editor: name, tags, the **mode** the prompt is sent in (plan, auto, ask, or the mode selected in the chat), private or shared, a description, and the text.

![Editing a prompt](assets/screenshots/prompt-editor.png)

While you type, the server reads the text and the editor shows:

- the **errors**, with their line (*unknown type 'zzz'*, *'x' is defined differently on line 1*, *write the type before the default: [hours:number=2]*); a prompt with errors cannot be saved;
- the **warnings**: brackets that look like a variable but are kept as text;
- the **variables** found, in order, with ● required / ○ optional, their kind and default. Give each one a **label** (shown in the form instead of the name) and a **help** text. The label and help follow the variable when you change the text; the rest always comes from the text.

**✨ turn values into variables** asks the chat model to rewrite the text with variables in place of the concrete values (hosts, services, paths, numbers): useful to turn a request that worked into a template. Check the result before saving.

## Using a prompt

- In the chat, type **/** at the start of the message and some words of the name, tags or text (`/disk`); **↑ ↓** choose, **Enter** uses, **Esc** closes. The **📚** button next to 📎 opens the same list.
- On the 📚 page, **▶ use**.

![Recalling a prompt with /](assets/screenshots/prompt-palette.png)

A form opens above the message box with the variables of the prompt, already known: required ones marked ●, defaults filled in, a menu of the SSH servers for `@server`, checkboxes for `+`. **Send** is enabled when every required variable has a value; the **preview** shows the text as it will be sent. **Ctrl+Enter** sends, **Esc** closes, **✎ edit before sending** puts the filled text in the message box to change it first.

![Filling in a prompt](assets/screenshots/prompt-fill.png)

The server fills in the text and checks the values: a number must be a number, a choice one of the choices, an `@server` one of the configured servers (by name or address). A prompt with a mode (e.g. *plan*) is sent in that mode for that request only; the mode you selected in the chat stays as it was.

**A message you type with [variables].** When you send a message that contains variables, the same form opens. If the brackets were not meant as variables, **send as typed** sends the message exactly as you wrote it; **📚 save as prompt** keeps it in the library.

**From the chat to the library.** Every message you sent has **📚 save as prompt** under it: the editor opens with its text.

## Generating a prompt

**✨ Generate** on the 📚 page: describe what you need (*"check that the backups of a VM are recent and the backup storage is not full"*) and the chat model writes the prompt, with its variables, name, tags and mode. It is not saved: the editor opens with it so you can check and change it. The model is given the variable syntax and the names of the SSH servers (so it uses `@server` rather than writing a server name in the text), writes in the language of your description and suggests *plan* for read-only checks, *ask* for changes. If it gets the syntax wrong it is asked once to fix it; what is still wrong is shown in the editor.

## Examples

**＋ Examples** adds six shared prompts to start from: *Health check*, *Pending updates*, *Service logs*, *Certificate expiry*, *Proxmox backup status* (plan mode) and *Restart a service* (ask mode). Only the ones that are not in the library yet are added, so an example you deleted comes back only when you ask.

## Sharing, export and import

A new prompt is **🔒 private** (only you see it); 🌐 shares it with everyone. As for recipes, everybody who can sign in can edit or delete a shared prompt. A name is unique among the shared prompts and among each user's private ones. Without sign-in (`INFRACHAT_AUTH=off`) every prompt is shared.

**⬇ Export** downloads the prompts you can see as JSON; **⬆ Import** adds the prompts of such a file (the variables are read again from each text; a prompt whose name is already used in the same place is skipped, with the reason).

Every change, use, generation, export and import is in the [audit trail](audit.md) (category `prompt`).
