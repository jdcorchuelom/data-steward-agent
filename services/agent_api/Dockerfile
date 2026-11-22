# Contexto de build: la RAÍZ del repositorio (necesita config/ y skills/).
#   docker build -f services/agent_api/Dockerfile -t steward-agent-api .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    STEWARD_ROOT=/app

WORKDIR /app
COPY services/agent_api/pyproject.toml /app/services/agent_api/pyproject.toml
COPY services/agent_api/steward_agents /app/services/agent_api/steward_agents
RUN pip install /app/services/agent_api \
 && python -m spacy download es_core_news_sm \
 && python -m spacy download en_core_web_sm

COPY config /app/config
COPY skills /app/skills

RUN useradd --system --uid 10001 --no-create-home steward && chown -R steward /app
USER steward

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["uvicorn", "steward_agents.app:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8080"]
