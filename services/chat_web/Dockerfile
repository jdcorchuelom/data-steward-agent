FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml ./
COPY steward_chat ./steward_chat
RUN pip install .

RUN useradd --create-home --uid 10001 app
USER app

ENV PORT=8080
EXPOSE 8080
# Cloud Run inyecta PORT; en local es 8080.
CMD ["sh", "-c", "uvicorn steward_chat.main:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
