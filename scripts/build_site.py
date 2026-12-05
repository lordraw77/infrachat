#!/usr/bin/env python3
"""Build the documentation site (static HTML) from docs/*.md into _site/.

    pip install markdown
    python3 scripts/build_site.py [--out _site]
    python3 -m http.server -d _site
"""
from __future__ import annotations

import argparse
import html
import shutil
from pathlib import Path

import markdown

from docs_pages import BRANCH, DOCS, PAGES, REPO, ROOT, read_source, title_of, to_site_links

VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()

CSS = """
:root{--bg:#fafcfa;--panel:#fff;--fg:#10201a;--mut:#58705f;--bd:#d4e0d7;--acc:#0a7a3a;--code:#eef4ef}
@media (prefers-color-scheme:dark){:root{--bg:#050805;--panel:#0a110b;--fg:#c9f5d4;--mut:#7fa48a;--bd:#1b2e20;--acc:#00ff66;--code:#0e180f}}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 ui-monospace,SFMono-Regular,Menlo,Consolas,"DejaVu Sans Mono",monospace}
a{color:var(--acc)}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:14px;padding:10px 20px;background:var(--panel);border-bottom:1px solid var(--bd)}
header .brand{display:flex;align-items:center;gap:10px;font-weight:700;color:var(--fg);text-decoration:none;font-size:18px}
header .brand img{width:30px;height:30px}
header nav{margin-left:auto;display:flex;gap:16px;font-size:14px}
header nav a{color:var(--mut);text-decoration:none}header nav a:hover{color:var(--acc)}
.layout{display:flex;max-width:1180px;margin:0 auto;gap:36px;padding:0 20px}
aside{width:230px;flex:none;padding:24px 0;position:sticky;top:58px;align-self:flex-start;max-height:calc(100vh - 58px);overflow:auto}
aside a{display:block;padding:5px 10px;margin:2px 0;border-left:2px solid transparent;color:var(--mut);text-decoration:none;font-size:14px}
aside a:hover{color:var(--fg)}aside a.cur{color:var(--acc);border-left-color:var(--acc);font-weight:700}
main{min-width:0;flex:1;padding:24px 0 60px}
main h1{font-size:30px;margin:.2em 0 .6em}main h2{margin-top:2em;padding-bottom:.25em;border-bottom:1px solid var(--bd)}main h3{margin-top:1.6em}
main img{max-width:100%;height:auto;border:1px solid var(--bd);border-radius:6px}
main p[align=center] img{border:0}
code{background:var(--code);padding:1px 6px;border-radius:4px;font-size:.92em}
pre{background:var(--code);padding:14px 16px;border-radius:6px;overflow:auto;border:1px solid var(--bd)}pre code{background:none;padding:0}
table{border-collapse:collapse;display:block;overflow:auto;max-width:100%}th,td{border:1px solid var(--bd);padding:6px 12px;text-align:left;vertical-align:top}th{background:var(--code)}
blockquote{margin:1em 0;padding:.6em 1em;border-left:3px solid var(--acc);background:var(--code);border-radius:0 6px 6px 0}blockquote p{margin:.3em 0}
footer{border-top:1px solid var(--bd);padding:18px 20px;text-align:center;color:var(--mut);font-size:13px}
@media (max-width:820px){.layout{flex-direction:column;gap:0}aside{position:static;width:auto;max-height:none;padding:12px 0;display:flex;flex-wrap:wrap;gap:4px}aside a{border:1px solid var(--bd);border-radius:6px}}
"""


def render(src: str, title: str, out_name: str) -> str:
    text = to_site_links(read_source(src))
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "toc", "sane_lists"])
    nav = "\n".join(
        f'<a href="{h}"{" class=cur" if h == out_name else ""}>{html.escape(t)}</a>' for _s, t, _w, h in PAGES)
    page_title = "InfraChat" if out_name == "index.html" else f"{html.escape(title)} · InfraChat"
    edit = f"https://github.com/{REPO}/blob/{BRANCH}/{src}"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{page_title}</title>
<meta name="description" content="Chat with your Proxmox cluster and Linux servers: web UI and LLM agent over MCP.">
<link rel="icon" type="image/svg+xml" href="assets/logo.svg"><link rel="apple-touch-icon" href="assets/logo.png">
<style>{CSS}</style></head><body>
<header><a class="brand" href="index.html"><img src="assets/logo.svg" alt="">InfraChat</a>
<nav><a href="https://github.com/{REPO}">GitHub</a><a href="https://hub.docker.com/r/{REPO.split('/')[0]}/infrachat">Docker Hub</a>
<a href="https://github.com/{REPO}/releases">Releases</a></nav></header>
<div class="layout"><aside>{nav}</aside><main>{body}</main></div>
<footer>InfraChat {VERSION} · <a href="{edit}">Edit this page on GitHub</a></footer>
</body></html>
"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(ROOT / "_site"))
    out = Path(ap.parse_args().out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copytree(DOCS / "assets", out / "assets")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    for src, fallback, _wiki, name in PAGES:
        (out / name).write_text(render(src, title_of(read_source(src), fallback), name), encoding="utf-8")
    print(f"site written to {out} ({len(PAGES)} pages)")


if __name__ == "__main__":
    main()
