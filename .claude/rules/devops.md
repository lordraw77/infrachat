---
paths:
  - "Dockerfile*"
  - "docker-compose*"
  - "Makefile"
  - "scripts/**"
---

# DevOps & Infrastructure Standards

- **Dockerfile:** Always use multi-stage builds, run as a non-root user, pin base image digests/versions, and ensure `.dockerignore` is present and up to date.
- **Makefile:** Expose standard targets: `help`, `build`, `test`, `lint`, `run`, `logs`, `docker/build`, `docker/run`, `docker/stop`, `release`. Keep complex logic out of the Makefile and delegate to scripts.
- **Shell Scripts:** Keep scripts small, explicit, and idempotent. Always start with `set -euo pipefail`.
- **Configuration:** Provide sane environment defaults and document every variable in `.env.example`.