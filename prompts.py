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

import hashlib
import json
import re
import unicodedata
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
# A line of a pasted log (syslog, journalctl, timestamped application logs): its brackets are log text, such as
# "sshd[1058810]: Connection closed by user x port 42558 [preauth]" or "[INFO]", never variables.
_LOG_LINE = re.compile(
    r"""^\s*(?:
        (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+\d{1,2}:\d{2}:\d{2}   # Dec 21 09:54:46
      | \[?\d{4}-\d{2}-\d{2}[T\s]\d{1,2}:\d{2}(?::\d{2})?                                  # 2026-12-21 09:54
      | \[?\d{1,2}:\d{2}:\d{2}(?:[.,]\d+)?\]?\s                                              # 09:54:46.123
      | \S+\s+\S+\[\d+\]:\s                                                                  # host proc[123]:
    )""", re.X)
_OPEN, _CLOSE = "\x02", "\x03"   # around a rendered value; removed from user values by _clean_value
_NL = "\x04"                       # a newline inside a value while lines are processed


class PromptError(ValueError):
    """Rendering failed: `fields` maps each variable name to what is wrong with its value."""

    def __init__(self, fields: dict[str, str]):
        self.fields = fields
        super().__init__("; ".join(f"{k}: {v}" for k, v in fields.items()))


# --------------------------------------------------------------------------- scanning

def _code_spans(text: str) -> list[tuple[int, int]]:
    """Character ranges inside fenced code blocks, inline code and lines of a pasted log, where brackets are never
    variables."""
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
        elif _LOG_LINE.match(line):
            spans.append((pos, pos + len(line)))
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
    found_vars = variables(text)
    # the defaults and the choices are left out of strip_variables: they are checked on their own
    hidden = [v["default"] or "" for v in found_vars] + [c for v in found_vars for c in v.get("choices") or []]
    hint = looks_secret(name, description, strip_variables(text), *hidden) if looks_secret else ""
    if hint:
        raise ValueError("this looks like it contains a secret (password, token, private key)"
                         + (f": {hint}" if isinstance(hint, str) else "")
                         + ". Use a [variable] instead and fill it in when the prompt is used")
    meta = body.get("variables") if isinstance(body.get("variables"), list) else old.get("variables") or []
    found = merge_metadata(found_vars, meta)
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


# --------------------------------------------------------------------------- make generic

# "Make generic" (🪄): the concrete values of a request that worked once (host name, IP addresses, sizes, users,
# passwords, bridges, storage, images...) are found without the model and become [variables]. The user reviews them
# one by one (keep, rename, keep the value as the default or not) before the template is saved.

_IPV4 = re.compile(r"(?<![\w.])((?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d))"
                   r"(?:/(3[0-2]|[12]?\d))?(?!\w|\.\d|/\d)")
_MAC = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![\w:])")
_SIZE = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)(?:\s?(TB|GB|MB|TiB|GiB|MiB|tb|gb|mb)\b|([GMT])\b)")
_COUNT = re.compile(r"(?<![\w.,])(\d+)\s?(cores?|vcpus?|cpus?|sockets?|core)\b", re.I)
_IMAGE = re.compile(r"(?<![\w/.-])[\w.-]+\.(?:qcow2|img|iso|raw|vmdk|tar\.(?:gz|xz|zst))(?![\w-]|\.\w)")
_BRIDGE = re.compile(r"(?<![\w.-])(?:vmbr\d+(?:v\d+)?|(?:bond|ens|enp|eno|eth)\d\w*)(?![\w-]|\.\w)")
_USER_LINE = re.compile(r"^(?P<lead>[ \t]*(?:[-*+]|\d+[.)])?[ \t]*)(?P<user>[a-z_][\w.-]{0,31})[ \t]*/[ \t]*"
                        r"(?P<pwd>[^\s,;]+)",
                        re.M)
_USER_CONTEXT = re.compile(r"user|utent|account|login|credenzial|credential", re.I)
_SECRET_LABEL = re.compile(r"(?i)\b(password|passwd|passw|passphrase|pwd|secret|token|api[_-]?key|chiave)\b\s*[:=]\s*([^\s,;]+)")
_LABEL_LINE = re.compile(r"^(?P<lead>[ \t]*(?:[-*+]|\d+[.)])?[ \t]*)(?P<label>[^\n:=\[\]]{1,40}?)[ \t]*[:=][ \t]*"
                         r"(?P<value>[^\s\[\],;]+?)[ \t]*[,;.]?[ \t]*$", re.M)
_KEYWORD = re.compile(r"(?i)\b(storage|bridge|nodo|node|pool|vlan|hostname|gateway|utente|user|template|dominio|domain)"
                      r"\s+([\w][\w.-]*\w)")
_NOT_VALUES = {"si", "sì", "no", "yes", "true", "false", "on", "off", "none", "nessuno", "nessuna", "root", "localhost",
               "host", "default", "auto", "ok", "tutti", "all"}
_IDENTITY = {"hostname", "name", "ip", "mac", "vmid", "fqdn"}
_HINTS = [   # what a label or the words before a value say about it (Italian and English)
    (re.compile(r"host.?name|nome.?host|fqdn", re.I), "hostname"),
    (re.compile(r"gateway|\bgw\b", re.I), "gateway"),
    (re.compile(r"\bdns|nameserver", re.I), "dns"),
    (re.compile(r"\bnodo\b|\bnode\b", re.I), "node"),
    (re.compile(r"vmid", re.I), "vmid"),
    (re.compile(r"\bram\b|memor", re.I), "ram"),
    (re.compile(r"disc|disk", re.I), "disk"),
    (re.compile(r"\bcpu|core", re.I), "cores"),
    (re.compile(r"storage|\bpool\b", re.I), "storage"),
    (re.compile(r"bridge|vmbr|scheda di rete|\bnic\b|interfac", re.I), "bridge"),
    (re.compile(r"vlan", re.I), "vlan"),
    (re.compile(r"\btags?\b", re.I), "tags"),
    (re.compile(r"\bip\b|indirizzo|address", re.I), "ip"),
    (re.compile(r"immagine|image|\biso\b|template", re.I), "image"),
    (re.compile(r"dominio|domain", re.I), "domain"),
    (re.compile(r"utent|user", re.I), "user"),
    (re.compile(r"\bmac\b", re.I), "mac"),
    (re.compile(r"\bnome\b|\bname\b", re.I), "name"),
]
_EXTRA_WORDS = re.compile(r"aggiun|extra|second|addition|altro|other|secondar", re.I)
_UNIT_FAMILY = {"tb": "T", "tib": "T", "t": "T", "gb": "G", "gib": "G", "g": "G", "mb": "M", "mib": "M", "m": "M"}
MAX_EXTRA = 20


def strip_variables(text: str) -> str:
    """The text without its [variables] (and other bracketed parts): what the secret check reads."""
    return _CANDIDATE.sub("", text or "")


def _ascii_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()
    s = re.sub(r"^[0-9_]+", "", s)
    return s[:30].rstrip("_")


def _hint(text: str, start: int, fallback: str) -> str:
    """A variable name for the value at `start`, from the words just before it, else from the label of its line."""
    line_start = text.rfind("\n", 0, start) + 1
    before = text[line_start:start]
    near = before[-30:]
    label = before.split(":")[0] if ":" in before else ""
    for source in (near, label):
        best, at = "", -1
        for rx, name in _HINTS:       # the closest word to the value wins: "Disk: 50 GB on storage X" -> storage
            for m in rx.finditer(source):
                if m.start() > at:
                    best, at = name, m.start()
        if best:
            if best in ("disk", "bridge", "ip") and _EXTRA_WORDS.search(before):
                return "extra_" + best
            return best
    return _ascii_name(label.strip(" -*+\t")) or fallback


def _safe_default(v: str) -> bool:
    return bool(v) and not any(c in v for c in "[]\n") and len(v) <= 200


def generalize(text: str, *, servers: Iterable[str] = (), overrides: Optional[dict] = None,
               extra: Iterable[str] = (), looks_secret=None) -> dict:
    """Find the concrete values of `text` and turn them into [variables] (🪄 Make generic). No model is used.

    `servers`: names and addresses of the configured SSH servers (a value equal to one becomes @server).
    `overrides`: {candidate id: {"use": bool, "name": str, "default": bool}} chosen by the user in the preview.
    `extra`: values the user picked by hand (every occurrence becomes a variable).
    `looks_secret`: the secret check of the save (memory.looks_secret); a value it flags is treated as a password:
    masked, never kept as a default (a default is not seen by the check once the prompt is saved).

    Returns {"text": the template, "candidates": [...], "variables", "errors", "warnings"} (the parse of the
    template). Each candidate: {id, name, value, type, kind, line, count, use, default, required, secret, note}; the
    value of a password is masked. The id is stable for the same value, so the overrides survive a new analysis."""
    text = (text or "").replace("\r\n", "\n")
    if len(text) > MAX_TEXT:
        raise ValueError(f"the text is longer than {MAX_TEXT} characters")
    overrides = overrides if isinstance(overrides, dict) else {}
    protected = _code_spans(text) + [(m.start(), m.end()) for m in _CANDIDATE.finditer(text)]
    try:
        reserved = {v["name"] for v in parse(text)["variables"]}
    except Exception:  # noqa: BLE001 - only used to avoid a clash of names
        reserved = set()
    taken: list[tuple[int, int]] = []
    groups: dict[tuple, dict] = {}
    pwd_keys: dict[tuple[str, str], tuple] = {}   # (password name, value) -> group key: one variable per value

    def free(a: int, b: int) -> bool:
        return not any(x < b and a < y for x, y in taken) and not any(x < b and a < y for x, y in protected)

    def add(key: tuple, a: int, b: int, value: str, hint: str, *, type_: str = "text", kind: str,
            secret: bool = False, note: str = "") -> bool:
        if not free(a, b):
            return False
        g = groups.get(key)
        if g is None:
            if len(groups) >= MAX_VARIABLES:
                return False
            g = groups[key] = {"key": key, "value": value, "hint": hint, "type": type_, "kind": kind,
                               "secret": secret, "note": note, "spans": []}
        g["spans"].append((a, b))
        taken.append((a, b))
        return True

    # users and passwords: "root / s3cret" lines in a list about users
    for m in _USER_LINE.finditer(text):
        ctx = text[max(0, m.start() - 200):m.end()]      # the line and the ones just above it
        if not _USER_CONTEXT.search(ctx):
            continue
        user, pwd = m.group("user"), m.group("pwd")
        if user == "root":
            pname = "root_password"
        else:
            add(("text", user), m.start("user"), m.end("user"), user, "user", kind="user")
            pname = "user_password" if ("text", user) in groups and len(
                [g for g in groups.values() if g["kind"] == "user"]) <= 1 else _ascii_name(user) + "_password"
        key = pwd_keys.get((pname, pwd))
        if key is None:
            n = sum(1 for p, _ in pwd_keys if p == pname)
            key = pwd_keys[(pname, pwd)] = ("secret", pname) if n == 0 else ("secret", pname, n)
        add(key, m.start("pwd"), m.end("pwd"), pwd, pname, kind="password", secret=True)
    for m in _SECRET_LABEL.finditer(text):
        add(("secret", m.group(2)), m.start(2), m.end(2), m.group(2), "password", kind="password", secret=True)
    for m in _MAC.finditer(text):
        add(("text", m.group(0)), m.start(), m.end(), m.group(0), "mac", kind="MAC address")
    # the configured SSH servers before the addresses: an IP that is a server becomes an @server variable
    server_names = sorted({s for s in servers if s and len(s) >= 2}, key=len, reverse=True)
    for s in server_names:
        for m in re.finditer(r"(?<![\w.-])" + re.escape(s) + r"(?![\w-]|\.\w)", text):
            add(("text", s), m.start(), m.end(), s, _hint(text, m.start(), "host"), type_="server", kind="SSH server")
    for m in _IPV4.finditer(text):
        ip, prefix = m.group(1), m.group(2)
        if prefix is not None:
            n = int(prefix)
            host_bits = int.from_bytes(bytes(int(x) for x in ip.split(".")), "big") & ((1 << (32 - n)) - 1)
            if n < 31 and host_bits == 0:      # a network: 10.10.0.0/21 (a /31 or /32 is a host address)
                add(("text", m.group(0)), m.start(), m.end(), m.group(0), "network", kind="network")
                continue
            add(("prefix", prefix), m.start(2), m.end(2), prefix, "prefix", type_="number", kind="prefix length")
        hint = _hint(text, m.start(), "ip")
        add(("text", ip), m.start(1), m.end(1), ip, hint if hint in ("gateway", "dns", "extra_ip") else "ip",
            kind="IP address")
    for m in _IMAGE.finditer(text):
        add(("text", m.group(0)), m.start(), m.end(), m.group(0), "image", kind="image file")
    for m in _BRIDGE.finditer(text):
        hint = _hint(text, m.start(), "bridge")
        add(("text", m.group(0)), m.start(), m.end(), m.group(0), hint if hint in ("bridge", "extra_bridge") else "bridge",
            kind="network bridge")
    sizes: list[dict] = []
    for m in _SIZE.finditer(text):
        num, unit = m.group(1), (m.group(2) or m.group(3))
        fam = _UNIT_FAMILY[unit.lower()]
        hint = _hint(text, m.start(), "size")
        hint = (hint if hint in ("ram", "disk", "extra_disk") else "size") + "_" + fam.lower() + "b"
        if add(("size", num, fam), m.start(1), m.end(1), num, hint, type_="number", kind=f"size ({fam}B)"):
            sizes.append({"num": num, "fam": fam, "line": _line_of(text, m.start())})
    for m in _COUNT.finditer(text):
        add(("count", m.group(1), "cores"), m.start(1), m.end(1), m.group(1), "cores", type_="number", kind="cores")
    for m in _LABEL_LINE.finditer(text):
        value, label = m.group("value"), m.group("label").strip()
        if value.lower() in _NOT_VALUES or len(value) < 2 or label.lower().startswith(("http", "https")):
            continue
        if _NUMBER.match(value):
            add(("count", value, label.lower()), m.start("value"), m.end("value"), value,
                _hint(text, m.start("value"), "number"), type_="number", kind=f"“{label}”")
        else:
            add(("text", value), m.start("value"), m.end("value"), value, _hint(text, m.start("value"), "value"),
                kind=f"“{label}”")
    for m in _KEYWORD.finditer(text):
        value = m.group(2)
        if value.lower() in _NOT_VALUES or not re.search(r"[\d._-]", value):
            continue
        add(("text", value), m.start(2), m.end(2), value, _hint(text, m.start(2), "value"), kind=f"after “{m.group(1)}”")
    for value in list(extra)[:MAX_EXTRA]:
        value = str(value or "").strip()
        if not value or len(value) > 200 or "\n" in value:
            continue
        for m in re.finditer(r"(?<![\w.-])" + re.escape(value) + r"(?![\w-]|\.\w)", text):
            add(("text", value), m.start(), m.end(), value, _ascii_name(value) if not _NUMBER.match(value) else "number",
                type_="number" if _NUMBER.match(value) else "text", kind="picked by you")
    # the same value elsewhere is the same variable: hostname, user, storage written again further down
    for g in list(groups.values()):
        if g["key"][0] == "text" or g["secret"]:
            v = g["value"]
            for m in re.finditer(r"(?<![\w.-])" + re.escape(v) + r"(?![\w-]|\.\w)", text):
                if g["secret"]:
                    same = next((h for h in groups.values() if h["secret"] and h["value"] == v), g)
                    if same is not g:
                        continue
                if free(m.start(), m.end()):
                    g["spans"].append((m.start(), m.end()))
                    taken.append((m.start(), m.end()))

    # a value that looks like a secret (a random-looking token after an unknown label) is a password too
    if looks_secret:
        for g in groups.values():
            if not g["secret"] and looks_secret(g["value"]):
                g["secret"], g["note"] = True, "looks like a secret: asked every time, never kept as the default"

    # names, ids, choices of the user
    ordered = sorted(groups.values(), key=lambda g: min(a for a, _ in g["spans"]))
    used = set(reserved)
    candidates: list[dict] = []
    for g in ordered:
        cid = hashlib.sha1(repr(g["key"]).encode()).hexdigest()[:10]
        o = overrides.get(cid) if isinstance(overrides.get(cid), dict) else {}
        base = g["hint"] or "value"
        name, note = "", g["note"]
        want = str(o.get("name") or "").strip()
        if want:
            if not _BODY.match(want) or any(c in want for c in "?+:=") or len(want) > MAX_NAME:
                note = f"'{want}' is not a valid name (a letter, then letters, digits, _ . -)"
            elif want in used:
                note = f"the name '{want}' is already used"
            else:
                name = want
        if not name:
            name, i = base, 2
            while name in used:
                name, i = f"{base}{i}", i + 1
        used.add(name)
        use = o["use"] if isinstance(o.get("use"), bool) else True
        default_ok = not g["secret"] and _safe_default(g["value"])
        keep = (o["default"] if isinstance(o.get("default"), bool) else base.split("_")[0] not in _IDENTITY) \
            and default_ok
        candidates.append({"id": cid, "name": name, "value": "•" * 8 if g["secret"] else g["value"],
                           "type": g["type"], "kind": g["kind"], "line": _line_of(text, min(a for a, _ in g["spans"])),
                           "count": len(g["spans"]), "use": use, "default": keep, "can_default": default_ok,
                           "required": not keep, "secret": g["secret"], "note": note, "_g": g})

    # a size written twice in two units (64 GB = 65536 MB): the second one is left out, say so
    for c in candidates:
        g = c["_g"]
        if g["key"][0] == "size" and g["key"][2] == "M" and c["id"] not in overrides:
            for d in candidates:
                k = d["_g"]["key"]
                if k[0] == "size" and k[2] == "G" and d["line"] == c["line"] and _NUMBER.match(k[1]) and \
                        float(k[1].replace(",", ".")) * 1024 == float(g["value"].replace(",", ".")):
                    c["use"] = False
                    c["note"] = f"= [{d['name']}] × 1024: left as text, say in the prompt to convert it"

    # write the template: the first occurrence carries the definition, the others the bare [name]
    edits: list[tuple[int, int, str]] = []
    for c in candidates:
        if not c["use"]:
            continue
        g = c["_g"]
        spec = c["name"] + {"number": ":number", "server": ":@server"}.get(c["type"], "")
        if c["default"]:
            spec += "=" + g["value"]
        for i, (a, b) in enumerate(sorted(g["spans"])):
            edits.append((a, b, "[" + (spec if i == 0 else c["name"]) + "]"))
    out = text
    for a, b, repl in sorted(edits, reverse=True):
        out = out[:a] + repl + out[b:]
    for c in candidates:
        del c["_g"]
    parsed = parse(out)
    secrets_left = [g["value"] for g in groups.values() if g["secret"] and len(g["value"]) >= 4 and g["value"] in out]
    if secrets_left:
        parsed["warnings"].append({"line": 0, "message": "a password is still in the text: tick it to make it a "
                                                         "variable, or the prompt cannot be saved"})
    return {"text": out, "candidates": candidates, **parsed}
