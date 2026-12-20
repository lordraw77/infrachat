"""Prompt templates: variables written as `[...]` in a saved prompt (1.15).

A prompt is plain text with variables in square brackets. The variables are extracted when the prompt is saved and
stored with it, so a recalled prompt already knows which fields to ask for. This module has no I/O: it parses a text,
validates it, renders it with the values the user filled in, and checks the prompts sent by the API before they are
stored (`store.Store.save_prompt`).

Syntax, `[name?+:type=default]` (everything after the name is optional):

    [host]                    required, free text
    [service?]                optional
    [port=5432]               optional, with a default
    [hours:number]            required number
    [distro:debian|rhel]      required choice
    [distro:debian|rhel=rhel] choice with a default
    [host:@server]            one of the configured SSH servers   (@vm: a Proxmox VM / container)
    [hosts+:@server]          several of them, written as "a, b, c"
    \\[text]                  not a variable: written as "[text]"

A variable is required unless it has `?` or a default. The same name used several times is one variable; a bare
`[name]` refers to the definition written elsewhere, two different definitions are an error.

When a prompt is rendered, an optional variable left empty is removed; a line whose variables are all empty is removed
altogether, so "Only the service: [service?]" disappears when no service is given.

Square brackets that are not variables are left alone: `[ -f x ]` (no name right after the bracket), `arr[0]` and
`${a[i]}` (glued to a word), markdown links `[text](url)` and `[a][b]`, checkboxes `- [x]`, prose with spaces
(`[see below]`), and anything inside `inline code` or fenced code blocks.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Optional

MAX_TEXT = 20000
MAX_VARIABLES = 50
MAX_NAME = 40
MAX_VALUE = 2000
TYPES = ("text", "number", "choice", "server", "vm")
_SPECIAL = {"@server": "server", "@vm": "vm", "number": "number", "text": "text"}

# Candidate: a bracket pair on one line with no nested brackets.
_CANDIDATE = re.compile(r"\[([^\[\]\n]{1,200})\]")
# Full grammar of the text between the brackets.
_BODY = re.compile(
    r"^(?P<name>[^\W\d_][\w.-]*)"        # a letter (accents included), then letters, digits, _ . -
    r"(?P<flags>[?+]{0,2})"
    r"(?::(?P<type>[^=]*))?"
    r"(?:=(?P<default>.*))?$",
    re.UNICODE,
)
# Looks like an attempt at a variable (a name followed by a marker) but does not match the grammar.
_ALMOST = re.compile(r"^[^\W\d_][\w.-]*[?+:=]", re.UNICODE)
_LIST_MARKER = re.compile(r"^\s*([-*+]|\d+[.)])\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1")
_NUMBER = re.compile(r"^-?\d+(?:[.,]\d+)?$")
_OPEN, _CLOSE = "\x02", "\x03"   # around a rendered value; removed from user values by _clean_value
_NL = "\x04"                       # a newline inside a value while lines are processed


class PromptError(ValueError):
    """Rendering failed: `fields` maps each variable name to what is wrong with its value."""

    def __init__(self, fields: dict[str, str]):
        self.fields = fields
        super().__init__("; ".join(f"{k}: {v}" for k, v in fields.items()))


# --------------------------------------------------------------------------- scanning

def _code_spans(text: str) -> list[tuple[int, int]]:
    """Character ranges inside fenced code blocks and inline code, where brackets are never variables."""
    spans: list[tuple[int, int]] = []
    pos, fence_start, fence = 0, -1, ""
    for line in text.splitlines(keepends=True):
        m = _FENCE.match(line)
        if fence_start >= 0:
            if m and m.group(1) == fence:
                spans.append((fence_start, pos + len(line)))
                fence_start = -1
        elif m:
            fence_start, fence = pos, m.group(1)
        else:
            for c in _INLINE_CODE.finditer(line):
                spans.append((pos + c.start(), pos + c.end()))
        pos += len(line)
    if fence_start >= 0:                      # an unclosed fence runs to the end of the text
        spans.append((fence_start, len(text)))
    return spans


def _inside(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in spans)


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _is_variable_bracket(text: str, m: re.Match) -> bool:
    """Context rules: the brackets are prose, code or markdown rather than a variable."""
    start, end = m.start(), m.end()
    before = text[start - 1] if start else ""
    after = text[end] if end < len(text) else ""
    if before == "\\":                         # escaped
        return False
    if before and (before.isalnum() or before in ("_", "]", "$", "[", "}")):   # arr[0], ${a[i]}, [a][b], [[x]]
        return False
    if after in ("(", "["):                    # [text](url), [a][b]
        return False
    body = m.group(1)
    line_start = text.rfind("\n", 0, start) + 1
    if body in ("x", "X") and _LIST_MARKER.match(text[line_start:start] or " "):   # - [x] checkbox
        return False
    return True


def _occurrences(text: str):
    """Yield (match, parsed body or None) for every bracket pair that is a variable or nearly one."""
    spans = _code_spans(text)
    for m in _CANDIDATE.finditer(text):
        if _inside(m.start(), spans) or not _is_variable_bracket(text, m):
            continue
        b = _BODY.match(m.group(1))
        t = (b.group("type") or "").strip() if b else ""
        if t and "|" not in t and re.search(r"\s", t):   # [note: see below] is prose, not a type
            b = None
        yield m, b


# --------------------------------------------------------------------------- parsing

def _definition(b: re.Match) -> tuple[Optional[dict], Optional[str]]:
    """The variable defined by one occurrence, or an error message."""
    name, flags = b.group("name"), b.group("flags") or ""
    if len(name) > MAX_NAME:
        return None, f"the name '{name[:MAX_NAME]}…' is longer than {MAX_NAME} characters"
    if len(set(flags)) != len(flags):
        return None, f"'{name}': '{flags[0]}' written twice"
    raw_type = b.group("type")
    default = b.group("default")
    var: dict[str, Any] = {"name": name, "required": True, "multiple": "+" in flags, "type": "text",
                           "default": None, "choices": [], "label": "", "help": ""}
    if raw_type is not None:
        t = raw_type.strip()
        if not t:
            return None, f"'{name}': nothing after ':' (a type such as number, @server, @vm or choices a|b|c)"
        if "|" in t:
            choices = [c.strip() for c in t.split("|")]
            if any(not c for c in choices):
                return None, f"'{name}': an empty choice in '{t}'"
            if len(set(choices)) != len(choices):
                return None, f"'{name}': a choice is listed twice in '{t}'"
            var["type"], var["choices"] = "choice", choices
        elif t in _SPECIAL:
            var["type"] = _SPECIAL[t]
        else:
            return None, (f"'{name}': unknown type '{t}' (use number, @server, @vm, or choices separated by |, "
                          f"e.g. {name}:a|b)")
    if raw_type is None and default is not None:
        wrong = re.search(r"^(?P<d>.*):(?P<t>number|text|@server|@vm|[^:]*\|[^:]*)$", default.strip())
        if wrong:
            return None, (f"'{name}': write the type before the default: "
                          f"[{name}{flags}:{wrong.group('t')}={wrong.group('d')}]")
    if var["multiple"] and var["type"] not in ("choice", "server", "vm"):
        return None, f"'{name}': '+' (several values) is only for choices, @server and @vm"
    if default is not None:
        default = default.strip()
        if not default:
            return None, f"'{name}': nothing after '=' (write a default, or use '?' for an optional variable)"
        values = _split_multi(default) if var["multiple"] else [default]
        if var["type"] == "number" and not _NUMBER.match(default):
            return None, f"'{name}': the default '{default}' is not a number"
        if var["type"] == "choice" and any(v not in var["choices"] for v in values):
            return None, f"'{name}': the default '{default}' is not one of the choices"
        var["default"] = default
    var["required"] = "?" not in flags and var["default"] is None
    return var, None


def _spec(var: dict) -> tuple:
    return (var["required"], var["multiple"], var["type"], var["default"], tuple(var["choices"]))


def parse(text: str) -> dict:
    """Variables of a prompt, in order of first appearance, with errors and warnings by line.

    {"variables": [{name, required, multiple, type, default, choices, label, help, order}],
     "errors": [{"line", "message"}], "warnings": [{"line", "message"}]}
    """
    text = text or ""
    errors: list[dict] = []
    warnings: list[dict] = []
    if len(text) > MAX_TEXT:
        return {"variables": [], "warnings": [],
                "errors": [{"line": 0, "message": f"the prompt is longer than {MAX_TEXT} characters"}]}
    defined: dict[str, dict] = {}        # name -> definition (from an occurrence with a spec)
    defined_at: dict[str, int] = {}
    order: list[str] = []
    for m, b in _occurrences(text):
        line = _line_of(text, m.start())
        if b is None:
            if _ALMOST.match(m.group(1)):
                warnings.append({"line": line, "message": f"'[{m.group(1)}]' looks like a variable but is not "
                                                          "valid: it is kept as text"})
            continue
        var, err = _definition(b)
        if err:
            errors.append({"line": line, "message": err})
            continue
        name = var["name"]
        if name not in order:
            order.append(name)
        bare = m.group(1) == name
        if bare:
            continue
        if name in defined and _spec(defined[name]) != _spec(var):
            errors.append({"line": line, "message": f"'{name}' is defined differently on line {defined_at[name]}: "
                                                    "write the full definition once and [name] elsewhere"})
            continue
        defined.setdefault(name, var)
        defined_at.setdefault(name, line)
    variables = []
    for i, name in enumerate(order):
        var = dict(defined.get(name) or _definition(_BODY.match(name))[0])
        var["order"] = i
        variables.append(var)
    if len(variables) > MAX_VARIABLES:
        errors.append({"line": 0, "message": f"more than {MAX_VARIABLES} variables"})
    return {"variables": variables, "errors": errors, "warnings": warnings}


def variables(text: str) -> list[dict]:
    """The variables of a valid prompt; raises ValueError with the first errors otherwise."""
    p = parse(text)
    if p["errors"]:
        raise ValueError("; ".join((f"line {e['line']}: " if e["line"] else "") + e["message"]
                                   for e in p["errors"][:5]))
    return p["variables"]


def merge_metadata(new: list[dict], old: Iterable[dict]) -> list[dict]:
    """Keep the label and help the user wrote, matched by name, when the text is edited and parsed again.

    The rest (required, type, default, choices) always comes from the text."""
    meta = {v.get("name"): v for v in old or [] if isinstance(v, dict)}
    out = []
    for v in new:
        v = dict(v)
        o = meta.get(v["name"]) or {}
        v["label"] = _clean_meta(o.get("label"), 80) or v.get("label", "")
        v["help"] = _clean_meta(o.get("help"), 300) or v.get("help", "")
        out.append(v)
    return out


def _clean_meta(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


# --------------------------------------------------------------------------- rendering

def _clean_value(value: Any) -> str:
    """A value as text, without the control characters render() uses as markers."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(value)).strip()


def _split_multi(value: Any) -> list[str]:
    items = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    return [s for s in (_clean_value(i) for i in items) if s]


def _resolve(var: dict, raw: Any, servers: Optional[Iterable[str]], vms: Optional[Iterable[str]]) -> tuple[str, Optional[str]]:
    """The text that replaces a variable, or an error for this field."""
    single =_clean_value(raw) if raw is not None and not isinstance(raw, (list, tuple)) else ""
    if isinstance(raw, (list, tuple)) and not var["multiple"]:
        values = _split_multi(raw)
    else:
        values = _split_multi(raw) if var["multiple"] else ([single] if single else [])
    if not values and var.get("default") is not None:
        values = _split_multi(var["default"]) if var["multiple"] else [var["default"]]
    if not values:
        return "", ("required" if var["required"] else None)
    if not var["multiple"] and len(values) > 1:
        return "", "only one value"
    if any(len(v) > MAX_VALUE for v in values):
        return "", f"longer than {MAX_VALUE} characters"
    if any("\n" in v for v in values) and var["type"] != "text":
        return "", "one line only"
    if var["type"] == "number" and not all(_NUMBER.match(v) for v in values):
        return "", "not a number"
    if var["type"] == "choice":
        bad = [v for v in values if v not in var["choices"]]
        if bad:
            return "", f"'{bad[0]}' is not one of: {', '.join(var['choices'])}"
    known = {"server": servers, "vm": vms}.get(var["type"])
    if known is not None:
        allowed = set(known)
        bad = [v for v in values if v not in allowed]
        if bad:
            return "", f"unknown {'server' if var['type'] == 'server' else 'VM'} '{bad[0]}'"
    return ", ".join(values), None


def _unescape(text: str) -> str:
    """`\\[` becomes `[`, except inside code where the backslash is part of the code."""
    spans = _code_spans(text)
    out, last = [], 0
    for m in re.finditer(r"\\\[", text):
        if _inside(m.start(), spans):
            continue
        out.append(text[last:m.start()])
        last = m.start() + 1
    out.append(text[last:])
    return "".join(out)


def render(text: str, values: Optional[dict] = None, *, servers: Optional[Iterable[str]] = None,
           vms: Optional[Iterable[str]] = None) -> str:
    """The prompt with its variables replaced by `values` (name -> string, or list for `+` variables).

    `servers` / `vms`, when given, are the names accepted by @server / @vm variables. Raises ValueError for an invalid
    prompt and PromptError (with the problem of each field) for missing or invalid values."""
    vars_ = {v["name"]: v for v in variables(text)}
    values = values or {}
    servers = list(servers) if servers is not None else None
    vms = list(vms) if vms is not None else None
    resolved: dict[str, str] = {}
    problems: dict[str, str] = {}
    for name, var in vars_.items():
        val, err = _resolve(var, values.get(name), servers, vms)
        if err:
            problems[name] = err
        resolved[name] = val
    if problems:
        raise PromptError(problems)

    # Replace occurrence by occurrence, remembering which lines had only empty variables.
    out: list[str] = []
    last = 0
    line_has_value: dict[int, bool] = {}
    for m, b in _occurrences(text):
        if b is None:
            continue
        name = b.group("name")
        if name not in resolved:
            continue
        line = _line_of(text, m.start())
        line_has_value[line] = line_has_value.get(line, False) or bool(resolved[name])
        out.append(text[last:m.start()])
        out.append(_OPEN + resolved[name].replace("\n", _NL) + _CLOSE)   # markers: the value is never unescaped or parsed again
        last = m.end()
    out.append(text[last:])
    filled = "".join(out)

    lines = filled.split("\n")
    kept = []
    for i, line in enumerate(lines, 1):
        if i in line_has_value and not line_has_value[i]:
            continue                                  # every variable on this line is empty
        if i in line_has_value:
            empty = re.escape(_OPEN + _CLOSE)
            line = re.sub(r"(?<=\S)[ \t]*" + empty + r"[ \t]*(?=\S)", " ", line)   # "a [x?] b" -> "a b"
            line = re.sub(empty + r"[ \t]*", "", line).rstrip()
        kept.append(line)
    result = "\n".join(kept)
    result = re.sub(r"\n{3,}", "\n\n", result)
    # Unescape \[ in the template text only, then drop the markers around the values.
    parts = re.split("(" + _OPEN + "[^" + _OPEN + _CLOSE + "]*" + _CLOSE + ")", result)
    text_out = "".join(p[1:-1] if p.startswith(_OPEN) else _unescape(p) for p in parts)
    return text_out.replace(_NL, "\n").strip()


# --------------------------------------------------------------------------- library entries

MODES = ("", "plan", "auto", "ask")
EXPORT_FORMAT = "infrachat-prompts"
MAX_IMPORT = 500
_SLUG = re.compile(r"[^a-z0-9]+")


def slug(name: str) -> str:
    return _SLUG.sub("-", str(name or "").lower()).strip("-")[:120]


def prepare(body: dict, old: Optional[dict] = None, *, can_be_private: bool = True,
            looks_secret=None) -> dict:
    """A prompt from the API (create, or edit of `old`), checked and with its variables extracted.

    Fields missing from `body` keep the value of `old`. The variables always come from the text; the label and help
    written by the user (in `body["variables"]`, or else the stored ones) are kept by name. Raises ValueError."""
    old = old or {}
    if not isinstance(body, dict):
        raise ValueError("expected a JSON object")

    def field(key: str, default: Any = "") -> Any:
        return body[key] if key in body else old.get(key, default)

    name = " ".join(str(field("name") or "").split())[:120]
    text = str(field("text") or "").replace("\r\n", "\n").strip()
    if not name or not slug(name):
        raise ValueError("the prompt needs a name")
    if not text:
        raise ValueError("the prompt is empty")
    description = " ".join(str(field("description") or "").split())[:500]
    tags = ", ".join(t for t in (" ".join(x.split()) for x in re.split(r"[,;]", str(field("tags") or ""))) if t)[:200]
    mode = str(field("mode") or "").strip().lower()
    if mode not in MODES:
        raise ValueError(f"unknown mode '{mode}' (plan, auto or ask)")
    # "password=[pwd]" is the right way to write it: the variables are left out of the check
    if looks_secret and looks_secret(name, description, _CANDIDATE.sub("", text)):
        raise ValueError("this looks like it contains a secret (password, token, private key): use a [variable] "
                         "instead and fill it in when the prompt is used")
    meta = body.get("variables") if isinstance(body.get("variables"), list) else old.get("variables") or []
    found = merge_metadata(variables(text), meta)
    return {"key": slug(name), "name": name, "text": text, "description": description, "tags": tags, "mode": mode,
            "variables": found, "private": bool(field("private", True)) and can_be_private}


def matches(p: dict, q: str) -> bool:
    """Every word of `q` is in the name, description, tags or text of the prompt."""
    hay = f"{p['name']} {p['description']} {p['tags']} {p['text']}".lower()
    return all(w in hay for w in q.lower().split())


def export(items: list[dict]) -> dict:
    keep = ("name", "text", "description", "tags", "mode", "variables", "private")
    return {"format": EXPORT_FORMAT, "version": 1, "prompts": [{k: p[k] for k in keep} for p in items]}


def import_items(data: Any) -> list[dict]:
    """The prompts of an export file (not yet validated: each one goes through prepare())."""
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT or not isinstance(data.get("prompts"), list):
        raise ValueError("not an InfraChat prompt export")
    if len(data["prompts"]) > MAX_IMPORT:
        raise ValueError(f"more than {MAX_IMPORT} prompts")
    return [p for p in data["prompts"] if isinstance(p, dict)]


# --------------------------------------------------------------------------- generator

GENERATOR_SYSTEM = """You write reusable prompt templates for InfraChat, an assistant that manages Proxmox and Linux \
servers over SSH by running tools. A template is a request the user sends often, with [variables] filled in each time.

Variable syntax (everything after the name is optional, in this order: name, ?, +, :type, =default):
  [host]                     required free text
  [service?]                 optional; a line whose variables are all empty is removed, so put optional parts on their own line
  [port=5432]                with a default (so not required)
  [hours:number]             a number
  [distro:debian|rhel|ubuntu] a choice; [distro:debian|rhel=debian] with a default
  [host:@server]             one of the configured SSH servers; [hosts+:@server] several of them
  [vm:@vm]                   a Proxmox VM or container
Names: letters, digits, _ . - (start with a letter), in English, short and clear (host, service, since_hours).
Use the same name again ([host]) to repeat a value. Never put [ ] around anything that is not a variable; write a
literal bracket as \\[.

Rules:
- Write the template in the language the user writes in.
- Make it specific and safe: say what to check first, what output to show (e.g. a table), and ask to confirm before
  changing anything when the task changes things.
- Values that change from one use to the next (hosts, services, paths, versions, sizes, dates) become variables; use
  @server for a host that is one of the SSH servers. Required only what the request cannot work without.
- Never put passwords, tokens or keys in the template: make them variables or leave them out.
- mode: "plan" for read-only analysis, "ask" for changes on production, "auto" for routine safe tasks, "" if unsure.

Reply with JSON only, no other text:
{"name": "short title", "description": "one sentence", "tags": "comma, separated", "mode": "plan|auto|ask|", "text": "the template"}"""

MAX_GOAL = 4000


def generator_messages(*, goal: str = "", message: str = "", servers: Iterable[str] = ()) -> list[dict]:
    """The request to the model: write a template from a description (`goal`), or turn a message that was sent in the
    chat into a template (`message`: its concrete values become variables)."""
    srv = ", ".join(list(servers)[:30]) or "(none configured)"
    if message:
        task = ("Turn this request, sent in the chat, into a reusable template: keep its wording and intent, and replace "
                "the concrete values (host names, services, paths, numbers, versions) with [variables], with the value "
                "used here as the default only when it is a sensible default for every use.\n\nREQUEST:\n"
                + message[:MAX_GOAL])
    else:
        task = "Write a template for this need:\n" + goal[:MAX_GOAL]
    return [{"role": "system", "content": GENERATOR_SYSTEM},
            {"role": "user", "content": f"Configured SSH servers (do not hard-code them, use @server): {srv}\n\n{task}"}]


def parse_generated(raw: str) -> dict:
    """The template in the model's reply: {name, description, tags, mode, text}. Raises ValueError when there is none."""
    text = re.sub(r"<think>.*?</think>\s*", "", raw or "", flags=re.S).strip()
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise ValueError("the model did not answer with a template")
    try:
        data = json.loads(m.group(0))
    except ValueError:
        raise ValueError("the model's answer is not valid JSON") from None
    if not isinstance(data, dict) or not str(data.get("text") or "").strip():
        raise ValueError("the model's answer has no template text")
    mode = str(data.get("mode") or "").strip().lower()
    tags = data.get("tags") or ""
    if isinstance(tags, list):
        tags = ", ".join(str(t) for t in tags)
    return {"name": " ".join(str(data.get("name") or "").split())[:120],
            "description": " ".join(str(data.get("description") or "").split())[:500],
            "tags": " ".join(str(tags).split())[:200],
            "mode": mode if mode in MODES else "",
            "text": str(data["text"]).replace("\r\n", "\n").strip()[:MAX_TEXT]}


def fix_request(errors: list[dict]) -> str:
    """What to tell the model when its template has syntax errors."""
    lines = "\n".join(f"- line {e['line']}: {e['message']}" if e.get("line") else f"- {e['message']}" for e in errors[:10])
    return f"The template has these errors in the [variables]:\n{lines}\nFix them and reply with the corrected JSON only."


# --------------------------------------------------------------------------- examples

EXAMPLES = [
    {"name": "Health check", "mode": "plan", "tags": "health, check",
     "description": "Load, memory, disks, failed services and recent errors of one or more servers.",
     "text": "Do a health check of [hosts+:@server]: uptime and load, memory and swap, disk usage (flag anything above "
             "[disk_pct:number=85]%), failed systemd units, and errors in the journal of the last [hours:number=24] hours.\n"
             "Finish with a table per host: OK / WARNING / CRITICAL and the reason."},
    {"name": "Pending updates", "mode": "plan", "tags": "updates, packages, security",
     "description": "Packages to update on the servers, security updates first; nothing is installed.",
     "text": "List the pending package updates on [hosts+:@server], with the security updates first, and say if a reboot "
             "is needed (new kernel, libc, systemd). Do not install anything.\n"
             "Only the packages matching: [package_filter?]\n"
             "Finish with a table: host, updates, security updates, reboot needed."},
    {"name": "Service logs", "mode": "plan", "tags": "logs, service, troubleshooting",
     "description": "Status and recent errors of a service, with the likely cause.",
     "text": "On [host:@server], show the status of the service [service] and its log of the last [minutes:number=60] "
             "minutes, errors and warnings first.\nLook for: [pattern?]\n"
             "Explain the most likely cause of the errors and what to check next; do not restart anything."},
    {"name": "Certificate expiry", "mode": "plan", "tags": "tls, certificates",
     "description": "TLS certificates that expire soon, on the servers or on the given endpoints.",
     "text": "Check the TLS certificates on [hosts+:@server] (web servers, /etc/ssl, /etc/pki, Let's Encrypt) and "
             "of these endpoints: [endpoints?]\n"
             "List every certificate with subject, issuer and expiry date, and mark the ones that expire within "
             "[days:number=30] days."},
    {"name": "Proxmox backup status", "mode": "plan", "tags": "proxmox, backup",
     "description": "Last backup of every VM and container, failed jobs and storage space.",
     "text": "For the Proxmox cluster, list the last backup of every VM and container (date, size, storage) and the "
             "backup jobs that failed in the last [days:number=7] days.\nOnly the VM or container: [vm?:@vm]\n"
             "Flag the guests without a backup newer than [max_age_days:number=2] days and the backup storages above "
             "80% full."},
    {"name": "Restart a service", "mode": "ask", "tags": "service, restart",
     "description": "Check, restart and verify a service, with the logs if it does not come back.",
     "text": "On [host:@server], restart the service [service] safely: check its configuration first if the service "
             "has a config test (nginx -t, apachectl configtest, sshd -t…), restart it, then verify it is active and "
             "listening. If it does not come back, show the last 50 lines of its log and stop."},
]
