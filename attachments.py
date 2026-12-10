"""Files and images attached to a chat message.

The chat model only ever receives text, so attachments work with any model:

* **text files** (logs, configs, YAML/JSON, CSV, scripts...) are decoded and pasted into the message;
* **PDF** and **Word (.docx)** files are converted to text (PDF with `pypdf` when it is installed);
* **images** (screenshots, photos of a screen or a rack) are read by a model that can see images (the
  *vision model*, see `server.vision_client`), which transcribes their text and describes them; the
  description goes into the message.

The original files are kept next to the chat (`data/uploads/<chat>/`) so the conversation can show them again.
"""
from __future__ import annotations

import base64
import io
import re
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from xml.etree import ElementTree

MAX_FILES = 10
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 40 * 1024 * 1024
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
_TEXT_EXT = re.compile(r"\.(txt|log|out|err|conf|cfg|cnf|ini|env|properties|ya?ml|json|jsonl|toml|xml|csv|tsv|md|rst|"
                       r"sh|bash|zsh|ps1|bat|py|js|ts|go|rs|java|c|h|cpp|rb|php|pl|lua|sql|tf|hcl|j2|tpl|service|"
                       r"timer|socket|rules|zone|list|repo|crt|pem|pub|csr|diff|patch|html?|css|nginx|vcl|"
                       r"dockerfile|containerfile)$", re.I)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")
VISION_HINT = re.compile(r"(^|[-_:/.])(vl|vision|llava|bakllava|moondream|minicpm-v|gemma3|pixtral|qwen2\.5vl|"
                         r"granite3\.2-vision|llama3\.2-vision|mistral-small3\.[12])", re.I)

VISION_PROMPT = """The user attached the image "{name}" to a request about their IT infrastructure.
Their request: «{question}»

Report what the image shows so that someone who cannot see it can answer the request:
- transcribe EXACTLY every readable text that matters: commands, output, error messages, log lines, configuration,
  table contents, hostnames, IP addresses, ports, versions, paths (keep line breaks; use a code block);
- describe the kind of image (terminal, web UI, dashboard, chart, diagram, photo...) and its relevant state:
  what is red/failed/highlighted, values of charts, selected options;
- do not answer the request and do not guess what is not visible.
Answer in the language of the request."""


class AttachmentError(ValueError):
    """An attachment that cannot be accepted (too big, unknown type, broken)."""


@dataclass
class Attachment:
    name: str
    mime: str
    data: bytes
    kind: str = ""                 # image | pdf | docx | text
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def meta(self) -> dict:
        return {"id": self.id, "name": self.name, "mime": self.mime, "size": len(self.data), "kind": self.kind}

    def data_url(self) -> str:
        return f"data:{self.mime};base64,{base64.b64encode(self.data).decode()}"


def safe_name(name: str) -> str:
    name = _SAFE_NAME.sub("_", Path(str(name or "file")).name).strip(" .") or "file"
    return name[:120]


def _kind(name: str, mime: str, data: bytes) -> str:
    low = name.lower()
    if mime in IMAGE_TYPES or (mime.startswith("image/") and low.rsplit(".", 1)[-1] in ("png", "jpg", "jpeg", "gif", "webp")):
        return "image"
    if mime == "application/pdf" or low.endswith(".pdf") or data[:5] == b"%PDF-":
        return "pdf"
    if low.endswith(".docx"):
        return "docx"
    if mime.startswith("text/") or _TEXT_EXT.search(low) or low.rsplit("/", 1)[-1] in ("dockerfile", "makefile") \
            or mime in ("application/json", "application/xml", "application/x-yaml", "application/x-sh"):
        return "text"
    if b"\0" not in data[:8192]:   # unknown extension but no binary bytes: try it as text
        try:
            data[:65536].decode("utf-8")
            return "text"
        except UnicodeDecodeError:
            pass
    raise AttachmentError(f"{name}: unsupported file type ({mime or 'unknown'}): attach text, PDF, .docx or images")


def parse(items: Any) -> list[Attachment]:
    """Validate the `attachments` of a chat request: [{name, type, data (base64)}]."""
    if not items:
        return []
    if not isinstance(items, list):
        raise AttachmentError("attachments must be a list")
    if len(items) > MAX_FILES:
        raise AttachmentError(f"at most {MAX_FILES} files per message")
    out, total = [], 0
    for it in items:
        if not isinstance(it, dict):
            raise AttachmentError("invalid attachment")
        name = safe_name(it.get("name", ""))
        raw = str(it.get("data") or "")
        if raw.startswith("data:"):
            raw = raw.split(",", 1)[-1]
        try:
            data = base64.b64decode(raw, validate=True)
        except (ValueError, TypeError) as exc:
            raise AttachmentError(f"{name}: the content is not valid base64") from exc
        if not data:
            raise AttachmentError(f"{name}: the file is empty")
        if len(data) > MAX_FILE_BYTES:
            raise AttachmentError(f"{name}: larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise AttachmentError(f"the attachments exceed {MAX_TOTAL_BYTES // 1024 // 1024} MB in total")
        mime = str(it.get("type") or "").strip().lower()[:100]
        kind = _kind(name, mime, data)
        if kind == "image":
            mime = _image_mime(data)   # trust the bytes, not the declared type
        out.append(Attachment(name, mime or "application/octet-stream", data, kind))
    return out


def _image_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise AttachmentError("unsupported image format: use PNG, JPEG, GIF or WebP")


# ── text extraction ──────────────────────────────────────────────────────────
def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:   # pragma: no cover - pypdf is in requirements.txt
        raise AttachmentError("PDF support is not installed (pypdf)") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [f"--- page {i} ---\n{(p.extract_text() or '').strip()}" for i, p in enumerate(reader.pages, 1)]
    except Exception as exc:  # noqa: BLE001 - broken or encrypted PDF
        raise AttachmentError(f"the PDF cannot be read: {exc}") from exc
    text = "\n\n".join(pages).strip()
    if not re.sub(r"--- page \d+ ---", "", text).strip():
        raise AttachmentError("the PDF has no text (a scan?): attach the pages as images instead")
    return text


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise AttachmentError(f"the Word file cannot be read: {exc}") from exc
    lines = []
    for p in root.iter(f"{_W}p"):
        lines.append("".join(t.text or "" for t in p.iter(f"{_W}t")))
    return "\n".join(lines).strip()


def extract_text(a: Attachment) -> str:
    if a.kind == "pdf":
        return _pdf_text(a.data)
    if a.kind == "docx":
        return _docx_text(a.data)
    return _decode(a.data)


def clip(text: str, limit: int) -> tuple[str, bool]:
    """Keep the head and the tail (the end of a log is usually what matters)."""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.4)
    tail = limit - head
    return f"{text[:head]}\n\n[… {len(text) - limit} characters cut …]\n\n{text[-tail:]}", True


# ── images ───────────────────────────────────────────────────────────────────
def describe_image(llm: Any, model: str, a: Attachment, question: str, *, timeout: float,
                   extra: Optional[dict] = None) -> str:
    """Ask a vision model what the image shows. Returns its text."""
    prompt = VISION_PROMPT.format(name=a.name, question=(question or "(no text: the image is the request)")[:2000])
    resp = llm.chat.completions.create(
        model=model, temperature=0, timeout=timeout, **(extra or {}),
        messages=[{"role": "user", "content": [{"type": "text", "text": prompt},
                                               {"type": "image_url", "image_url": {"url": a.data_url()}}]}])
    text = (resp.choices[0].message.content if resp.choices else "") or ""
    text = re.sub(r"(?s)<think>.*?</think>", "", text).strip()
    if not text:
        raise AttachmentError("the vision model returned an empty description")
    return text


# ── the message given to the chat model ────────────────────────────────────────
def compose(text: str, parts: list[tuple[Attachment, str, str]]) -> str:
    """The user's text followed by one block per attachment: (attachment, content, note)."""
    blocks = [text.strip()] if text.strip() else []
    for a, content, note in parts:
        if a.kind == "image":
            head = f'[Attached image "{a.name}"{" — " + note if note else ""}. What it shows, as read by a vision model:]'
            blocks.append(f"{head}\n{content}")
        else:
            lang = Path(a.name).suffix.lstrip(".").lower()
            lang = lang if lang.isalnum() and len(lang) <= 10 and a.kind == "text" else ""
            head = f'[Attached file "{a.name}" ({a.kind}, {len(a.data)} bytes){" — " + note if note else ""}:]'
            fence = "````" if "```" in content else "```"
            blocks.append(f"{head}\n{fence}{lang}\n{content}\n{fence}")
    return "\n\n".join(blocks)


def process(atts: list[Attachment], question: str, *, char_limit: int,
            vision: Callable[[], tuple[Any, str]], timeout: float, extra: Callable[[], dict],
            emit: Callable[[str, dict], None], cancelled: Callable[[], bool] = lambda: False) -> str:
    """Read every attachment and return the full text of the user message. Emits one `attachment` event
    per file. A file that cannot be read is reported in the message (and the event) instead of failing the turn."""
    texts = [a for a in atts if a.kind != "image"]
    per_file = max(2000, char_limit // max(len(texts), 1))
    parts: list[tuple[Attachment, str, str]] = []
    for a in atts:
        if cancelled():
            break
        t0 = time.perf_counter()
        ev: dict[str, Any] = {**a.meta()}
        try:
            if a.kind == "image":
                llm, model = vision()
                ev["model"] = model
                content, note = describe_image(llm, model, a, question, timeout=timeout, extra=extra()), ""
            else:
                full = extract_text(a)
                content, cut = clip(full, per_file)
                note = f"long file: only the beginning and the end are shown, {per_file} of {len(full)} characters" if cut else ""
                ev["truncated"] = cut
            ev["chars"] = len(content)
        except Exception as exc:  # noqa: BLE001 - tell the model and the user, go on with the rest
            msg = str(exc) if isinstance(exc, AttachmentError) else f"{type(exc).__name__}: {exc}"
            if a.kind == "image" and not isinstance(exc, AttachmentError):
                if "timeout" in type(exc).__name__.lower() or "timed out" in str(exc).lower():
                    msg = ("the image model did not answer within the provider timeout (vision models are slow on "
                           "CPU: choose a faster or cloud one in Configuration › Models › Images)")
                else:
                    msg += " (check that the model can read images: Configuration › Models › Images)"
            content, note = f"(the file could not be read: {msg})", "not readable"
            ev["error"] = msg[:500]
        ev["sec"] = round(time.perf_counter() - t0, 2)
        emit("attachment", ev)
        parts.append((a, content, note))
    return compose(question, parts)


# ── storage next to the chat ───────────────────────────────────────────────────
def store(base: Path, chat: str, atts: list[Attachment]) -> None:
    d = base / chat
    d.mkdir(parents=True, exist_ok=True)
    for a in atts:
        (d / f"{a.id}_{a.name}").write_bytes(a.data)


def find(base: Path, chat: str, fid: str) -> Optional[Path]:
    if not re.fullmatch(r"[0-9a-f]{12}", fid or ""):
        return None
    d = base / chat
    if not d.is_dir():
        return None
    return next((f for f in d.iterdir() if f.name.startswith(fid + "_")), None)
