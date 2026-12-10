import base64
import io
import json
import types
import zipfile

import pytest
from fastapi.testclient import TestClient

NS = types.SimpleNamespace
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def answer(content=""):
    return NS(choices=[NS(message=NS(content=content, tool_calls=None))], usage=None)


def llm(create):
    return NS(chat=NS(completions=NS(create=create)))


@pytest.fixture()
def att(sv):
    return sv.attachments


def docx(*paras: str) -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paras)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


# ── parsing ──────────────────────────────────────────────────────────────────
def test_parse_detects_the_kind(att):
    out = att.parse([
        {"name": "nginx.conf", "type": "", "data": b64(b"server { listen 80; }")},
        {"name": "shot.png", "type": "image/png", "data": "data:image/png;base64," + b64(PNG)},
        {"name": "../../etc/passwd", "type": "text/plain", "data": b64(b"root:x:0:0")},
        {"name": "notes.docx", "type": "", "data": b64(docx("a"))},
        {"name": "noext", "type": "", "data": b64(b"just text")},
    ])
    assert [a.kind for a in out] == ["text", "image", "text", "docx", "text"]
    assert out[1].mime == "image/png" and out[2].name == "passwd"   # no path in the name


@pytest.mark.parametrize("items, err", [
    ([{"name": "x.bin", "type": "application/octet-stream", "data": b64(b"\0\1\2\3")}], "unsupported"),
    ([{"name": "x.txt", "data": "%%%"}], "base64"),
    ([{"name": "x.txt", "data": ""}], "empty"),
    ([{"name": f"{i}.txt", "data": b64(b"a")} for i in range(11)], "at most"),
    ([{"name": "x.png", "type": "image/png", "data": b64(b"not an image")}], "PNG"),
])
def test_parse_refuses_bad_files(att, items, err):
    with pytest.raises(att.AttachmentError, match=err):
        att.parse(items)


def test_text_extraction(att):
    a = att.parse([{"name": "w.docx", "data": b64(docx("First line", "Second"))}])[0]
    assert att.extract_text(a) == "First line\nSecond"
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(100, 100)
    buf = io.BytesIO()
    w.write(buf)
    pdf = att.parse([{"name": "scan.pdf", "data": b64(buf.getvalue())}])[0]
    with pytest.raises(att.AttachmentError, match="no text"):
        att.extract_text(pdf)
    lat = att.parse([{"name": "l.txt", "data": b64("perché".encode("latin-1"))}])[0]
    assert att.extract_text(lat) == "perché"


def test_long_files_keep_head_and_tail(att):
    text, cut = att.clip("A" * 5000 + "TAIL", 1000)
    assert cut and text.startswith("A" * 400) and text.endswith("TAIL") and "cut" in text


# ── processing ───────────────────────────────────────────────────────────────
def test_process_reads_files_and_describes_images(att):
    calls, events = [], []

    def create(**kw):
        calls.append(kw)
        return answer("<think>hmm</think>A terminal: `nginx: [emerg] bind() to 0.0.0.0:80 failed`")

    atts = att.parse([{"name": "error.png", "type": "image/png", "data": b64(PNG)},
                      {"name": "app.log", "data": b64(b"line1\nline2")}])
    out = att.process(atts, "why does nginx fail?", char_limit=8000, vision=lambda: (llm(create), "qwen3-vl:4b"),
                      timeout=30, extra=lambda: {"reasoning_effort": "none"}, emit=lambda e, d: events.append((e, d)))
    assert out.startswith("why does nginx fail?")
    assert '[Attached image "error.png"' in out and "bind() to 0.0.0.0:80 failed" in out and "<think>" not in out
    assert '[Attached file "app.log"' in out and "```log\nline1\nline2\n```" in out
    parts = calls[0]["messages"][0]["content"]
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,") and "why does nginx fail?" in parts[0]["text"]
    assert calls[0]["model"] == "qwen3-vl:4b" and calls[0]["reasoning_effort"] == "none"
    assert [d["name"] for e, d in events if e == "attachment"] == ["error.png", "app.log"]
    assert events[0][1]["model"] == "qwen3-vl:4b"


def test_a_failing_image_does_not_fail_the_message(att):
    def create(**kw):
        raise RuntimeError("model does not support images")

    events = []
    atts = att.parse([{"name": "x.png", "type": "image/png", "data": b64(PNG)}])
    out = att.process(atts, "look", char_limit=8000, vision=lambda: (llm(create), "m"), timeout=30,
                      extra=dict, emit=lambda e, d: events.append((e, d)))
    assert "could not be read" in out and "Configuration › Models" in out
    assert "does not support images" in events[0][1]["error"]


# ── vision model choice ──────────────────────────────────────────────────────
def test_vision_choice(sv, monkeypatch):
    monkeypatch.setattr(sv.S, "provider", "ollama")
    monkeypatch.setattr(sv.S, "model", "qwen3-coder-next")
    monkeypatch.setattr(sv, "provider_models", lambda p: ["llama3.2:3b", "qwen3-vl:4b"])
    assert sv.vision_choice() == ("ollama", "qwen3-vl:4b")        # an installed vision model
    monkeypatch.setattr(sv.S, "model", "gemma3:12b")
    assert sv.vision_choice() == ("ollama", "gemma3:12b")         # the chat model sees images
    monkeypatch.setenv("INFRACHAT_VISION_MODEL", "llava:7b")
    assert sv.vision_choice() == ("ollama", "llava:7b")           # explicit choice


def test_vision_settings(sv):
    c = TestClient(sv.app)
    r = c.put("/api/config/settings", json={"vision_provider": "ollama", "vision_model": "qwen3-vl:4b"})
    v = r.json()["settings"]["vision"]
    assert v["provider"] == "ollama" and v["model"] == "qwen3-vl:4b"
    assert c.put("/api/config/settings", json={"vision_provider": "nope"}).status_code == 400
    assert c.put("/api/config/settings", json={"vision_model": "a b"}).status_code == 400


# ── end to end ───────────────────────────────────────────────────────────────
def test_chat_with_attachments(sv, agent, monkeypatch):
    monkeypatch.setenv("INFRACHAT_STREAMING", "0")
    routed = []
    monkeypatch.setattr(agent, "route_request", lambda llm_, model, text, *a, **k: routed.append(text) or ["linux"])
    seen = []

    def create(**kw):
        seen.append(kw)
        if isinstance(kw["messages"][0]["content"], list):   # the vision call
            return answer("A Grafana panel: disk /var at 97%")
        return answer("The disk is almost full.")

    sv.S.llm, sv.S.model, sv.S.provider, sv.S.available = llm(create), "gemma3:4b", "ollama", ["linux"]
    c = TestClient(sv.app)
    body = {"message": "what is wrong?", "session": "att-1", "attachments": [
        {"name": "panel.png", "type": "image/png", "data": b64(PNG)},
        {"name": "df.txt", "type": "text/plain", "data": b64(b"/dev/sda1 50G 48G 2G 97% /var")}]}
    with c.stream("POST", "/api/chat", json=body) as r:
        text = "".join(r.iter_text())
    assert "event: attachment" in text and "event: answer" in text
    user = sv.S.sessions["att-1"][0]["content"]
    assert "disk /var at 97%" in user and "/dev/sda1 50G" in user
    assert routed == ["what is wrong?"]                       # routing sees only what the user typed
    events = c.get("/api/chats/att-1").json()["events"]
    files = next(d for e, d in events if e == "user")["files"]
    assert [f["name"] for f in files] == ["panel.png", "df.txt"]
    img = c.get(f"/api/chats/att-1/files/{files[0]['id']}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content == PNG
    txt = c.get(f"/api/chats/att-1/files/{files[1]['id']}")
    assert "attachment" in txt.headers["content-disposition"] and txt.headers["content-type"] == "application/octet-stream"
    assert c.get("/api/chats/att-1/files/000000000000").status_code == 404
    assert c.delete("/api/chats/att-1").status_code == 200
    assert not (sv.UPLOADS_DIR / "att-1").exists()


def test_files_only_message_and_bad_attachments(sv):
    sv.S.available = ["linux"]
    c = TestClient(sv.app)
    r = c.post("/api/chat", json={"message": "", "session": "att-2",
                                  "attachments": [{"name": "x.bin", "data": b64(b"\0\1")}]})
    assert r.status_code == 400 and "unsupported" in r.json()["error"]
    assert c.post("/api/chat", json={"message": " ", "session": "att-2"}).json()["error"] == "empty message"


def test_attachment_and_chunk_settings(sv, monkeypatch):
    monkeypatch.setattr(sv.S, "provider", "ollama")
    c = TestClient(sv.app)
    st = c.put("/api/config/settings", json={"attach_chars": "30000", "memory_chunk": "16000"}).json()["settings"]
    assert st["attach"]["chars_now"] == 30000 == sv.attach_chars() and st["memory"]["chunk_now"] == 16000 == sv.memory_chunk()
    assert c.put("/api/config/settings", json={"attach_chars": "10"}).status_code == 400
    st = c.put("/api/config/settings", json={"attach_chars": "", "memory_chunk": ""}).json()["settings"]
    assert st["attach"]["chars_now"] == 8000 and st["memory"]["chunk_now"] == 8000   # Ollama defaults


def test_a_slow_image_model_is_reported_as_such(att):
    class APITimeoutError(Exception):
        pass

    def create(**kw):
        raise APITimeoutError("Request timed out.")

    events = []
    atts = att.parse([{"name": "x.png", "type": "image/png", "data": b64(PNG)}])
    att.process(atts, "look", char_limit=8000, vision=lambda: (llm(create), "m"), timeout=30,
                extra=dict, emit=lambda e, d: events.append((e, d)))
    assert "did not answer within the provider timeout" in events[0][1]["error"]
