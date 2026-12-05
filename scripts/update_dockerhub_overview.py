#!/usr/bin/env python3
"""Update the Docker Hub repository description and overview from docs/dockerhub.md.

    DOCKERHUB_USERNAME=... DOCKERHUB_TOKEN=... python3 scripts/update_dockerhub_overview.py [repo]

The token needs write access to the repository (Docker Hub access token with read/write/delete).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHORT = "Chat with your Proxmox cluster and Linux servers: web UI + LLM agent over MCP (Angular + FastAPI)."
API = "https://hub.docker.com/v2"


def call(method: str, url: str, body: dict, token: str | None = None) -> dict:
    req = urllib.request.Request(
        url, method=method, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        sys.exit(f"Docker Hub API {method} {url} failed: HTTP {exc.code} {detail}")


def main() -> None:
    user, secret = os.getenv("DOCKERHUB_USERNAME"), os.getenv("DOCKERHUB_TOKEN")
    if not user or not secret:
        sys.exit("DOCKERHUB_USERNAME and DOCKERHUB_TOKEN must be set")
    repo = sys.argv[1] if len(sys.argv) > 1 else "infrachat"
    overview = (ROOT / "docs" / "dockerhub.md").read_text(encoding="utf-8")
    assert len(SHORT) <= 100 and len(overview) <= 25000, "description or overview too long for Docker Hub"
    token = call("POST", f"{API}/auth/token", {"identifier": user, "secret": secret})["access_token"]
    call("PATCH", f"{API}/repositories/{user}/{repo}/", {"description": SHORT, "full_description": overview}, token)
    print(f"Docker Hub overview of {user}/{repo} updated ({len(overview)} characters)")


if __name__ == "__main__":
    main()
