# ── Stage 1: build the Angular frontend ───────────────────────────────────────
# The compiled frontend is architecture-independent: build it once on the build host, even for multi-arch images.
FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npx ng build

# ── Stage 2: Python runtime + Docker CLI (docker-in-docker) ────────────────────
FROM python:3.12-slim
# The docker CLI lets mcp_agent.py start the MCP containers (`docker run -i ...`)
# against the host daemon (mounted socket) or a dind sidecar (DOCKER_HOST).
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py mcp_agent.py config_store.py cache.py directory.py store.py memory.py attachments.py hosts.py reports.py web.py prompts.py llmlog.py VERSION ./
COPY --from=frontend /app/dist/frontend/browser ./static
ARG VERSION=dev
LABEL org.opencontainers.image.title="InfraChat" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/lordraw77/infrachat"
ENV INFRACHAT_HOST=0.0.0.0 INFRACHAT_PORT=8765 PYTHONUNBUFFERED=1
EXPOSE 8765
CMD ["python", "server.py"]
