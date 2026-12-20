"""The documentation pages, shared by the site builder and the wiki sync.

`docs/*.md` is the single source. Pages link to each other as `other-page.md` and to images as
`assets/...`; each target rewrites them (to `.html` for the site, to wiki page names and raw
GitHub URLs for the wiki).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
REPO = os.getenv("GITHUB_REPOSITORY", "lordraw77/infrachat")
BRANCH = "main"

# (source file relative to the repository root, nav title, wiki page name, site file name)
PAGES = [
    ("docs/index.md", "Overview", "Home", "index.html"),
    ("docs/getting-started.md", "Getting started", "Getting-Started", "getting-started.html"),
    ("docs/user-guide.md", "User guide", "User-Guide", "user-guide.html"),
    ("docs/configuration.md", "Configuration", "Configuration", "configuration.html"),
    ("docs/authentication.md", "Authentication and users", "Authentication", "authentication.html"),
    ("docs/memory.md", "Memory", "Memory", "memory.html"),
    ("docs/prompts.md", "Prompts", "Prompts", "prompts.html"),
    ("docs/audit.md", "Audit trail", "Audit-Trail", "audit.html"),
    ("docs/reverse-proxy.md", "Reverse proxy", "Reverse-Proxy", "reverse-proxy.html"),
    ("docs/security.md", "Security", "Security", "security.html"),
    ("docs/architecture.md", "Architecture and API", "Architecture", "architecture.html"),
    ("docs/troubleshooting.md", "Troubleshooting", "Troubleshooting", "troubleshooting.html"),
    ("docs/development.md", "Development and releases", "Development", "development.html"),
    ("CHANGELOG.md", "Changelog", "Changelog", "changelog.html"),
]

# how a page refers to another one in the markdown sources
_LINK_NAMES = {Path(src).name if src.startswith("docs/") else "changelog.md": (wiki, html)
               for src, _t, wiki, html in PAGES}
_LINK_NAMES["changelog.md"] = ("Changelog", "changelog.html")
_MD_LINK = re.compile(r"\]\((?P<name>[A-Za-z0-9_-]+\.md)(?P<frag>#[^)\s]*)?\)")
_HREF_MD = re.compile(r'href="(?P<name>[A-Za-z0-9_-]+\.md)(?P<frag>#[^"]*)?"')


def read_source(src: str) -> str:
    return (ROOT / src).read_text(encoding="utf-8")


def title_of(text: str, fallback: str) -> str:
    m = re.search(r"^#\s+(.+)$", text, re.M)
    return m.group(1).strip() if m else fallback


def to_site_links(text: str) -> str:
    """other-page.md#x -> other-page.html#x (markdown links and raw HTML hrefs)."""
    def repl(m: re.Match) -> str:
        wiki_html = _LINK_NAMES.get(m.group("name"))
        return f"]({wiki_html[1] if wiki_html else m.group('name')}{m.group('frag') or ''})"

    def repl_href(m: re.Match) -> str:
        wiki_html = _LINK_NAMES.get(m.group("name"))
        return f'href="{wiki_html[1] if wiki_html else m.group("name")}{m.group("frag") or ""}"'
    return _HREF_MD.sub(repl_href, _MD_LINK.sub(repl, text))


def to_wiki(text: str, source: str) -> str:
    """Rewrite links and images so the page works inside the GitHub wiki."""
    def repl(m: re.Match) -> str:
        wiki_html = _LINK_NAMES.get(m.group("name"))
        return f"]({wiki_html[0] if wiki_html else m.group('name')}{m.group('frag') or ''})"

    text = _MD_LINK.sub(repl, text)
    raw = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/docs/assets/"
    text = re.sub(r"(\]\(|src=\")assets/", lambda m: m.group(1) + raw, text)
    note = (f"> _This page is generated from [`{source}`](https://github.com/{REPO}/blob/{BRANCH}/{source}) "
            f"in the repository. Edit it there: changes made in the wiki are overwritten._\n\n")
    return note + text
