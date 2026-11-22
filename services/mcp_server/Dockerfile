# Build from the REPOSITORY ROOT (config/, skills/ and the catalog are baked into the image):
#   docker build -f services/mcp_server/Dockerfile -t steward-mcp .
#   docker run -p 8000:8000 -e MCP_TOKEN=dev-token -e BACKEND_MODE=fake steward-mcp
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/app/.cache/huggingface \
    FASTEMBED_CACHE_PATH=/app/.cache/fastembed

WORKDIR /app

COPY services/mcp_server/pyproject.toml services/mcp_server/README.md ./svc/
COPY services/mcp_server/src ./svc/src
# `search` extra = qdrant-client + fastembed (dense multilingual + BM25). Drop it for a slim image
# (the server then uses the in-memory BM25 fallback).
ARG EXTRAS=search
RUN pip install "./svc[${EXTRAS}]"

COPY config ./config
COPY skills ./skills
COPY data/catalog ./data/catalog

ENV POLICY_PATH=/app/config/policy.yaml \
    PERSONAS_PATH=/app/config/personas.yaml \
    CATALOG_PATH=/app/data/catalog/catalog.json \
    SKILLS_DIR=/app/skills \
    BACKEND_MODE=fake \
    HOST=0.0.0.0 \
    PORT=8000

RUN useradd --system --uid 10001 --create-home steward \
    && mkdir -p /app/.cache && chown -R steward /app/.cache
USER steward

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)" || exit 1
CMD ["python", "-m", "steward_mcp.server"]
