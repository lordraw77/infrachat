#!/usr/bin/env python3
"""Write the documentation as GitHub wiki pages into a checkout of the wiki repository.

    git clone https://github.com/<owner>/<repo>.wiki.git wiki
    python3 scripts/sync_wiki.py wiki
    cd wiki && git add -A && git commit -m "Sync docs" && git push

The pages are generated from docs/*.md (see docs_pages.py); the wiki is overwritten on every run.
"""
from __future__ import annotations

import sys
from pathlib import Path

from docs_pages import BRANCH, PAGES, REPO, read_source, to_wiki


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    expected = {"_Sidebar.md", "_Footer.md"}
    for src, _title, wiki, _html in PAGES:
        (out / f"{wiki}.md").write_text(to_wiki(read_source(src), src), encoding="utf-8")
        expected.add(f"{wiki}.md")
    side = ["**[[InfraChat|Home]]**", ""]
    side += [f"- [{title}]({wiki})" for _src, title, wiki, _html in PAGES if wiki != "Home"]
    side += ["", f"[Source code](https://github.com/{REPO})", f"[Docs site](https://{REPO.split('/')[0]}.github.io/{REPO.split('/')[1]}/)"]
    (out / "_Sidebar.md").write_text("\n".join(side) + "\n", encoding="utf-8")
    (out / "_Footer.md").write_text(
        f"Generated from [`docs/`](https://github.com/{REPO}/tree/{BRANCH}/docs) in the repository.\n", encoding="utf-8")
    for old in out.glob("*.md"):  # remove pages that no longer exist in docs/
        if old.name not in expected:
            old.unlink()
    print(f"wiki pages written to {out} ({len(PAGES)} pages)")


if __name__ == "__main__":
    main()
