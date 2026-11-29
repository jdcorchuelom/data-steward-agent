"""Configuración: variables de entorno, policy.yaml y personas.yaml."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SERVICE_USERS = {"svc_clasificador"}  # identidad de servicio solo para /v1/clasificar


def find_root() -> Path:
    env = os.environ.get("STEWARD_ROOT")
    if env:
        return Path(env)
    here = Path(__file__).resolve()
    for p in here.parents:
        if (p / "config" / "policy.yaml").exists():
            return p
    return here.parents[3]


def _b(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass
class Settings:
    root: Path = field(default_factory=find_root)
    model_fast: str = field(default_factory=lambda: _b("MODEL_FAST", "claude-haiku-5-5"))
    model_smart: str = field(default_factory=lambda: _b("MODEL_SMART", "claude-sonnet-5-5"))
    llm_mode: str = field(default_factory=lambda: _b("LLM_MODE", "real"))
    anthropic_api_key: str = field(default_factory=lambda: _b("ANTHROPIC_API_KEY"))
    database_url: str = field(default_factory=lambda: _b("DATABASE_URL"))
    mcp_url: str = field(default_factory=lambda: _b("MCP_URL"))
    mcp_token: str = field(default_factory=lambda: _b("MCP_TOKEN"))
    mcp_audience: str = field(default_factory=lambda: _b("MCP_AUDIENCE"))   # Cloud Run: ID token de Google hacia el MCP
    agent_api_token: str = field(default_factory=lambda: _b("AGENT_API_TOKEN"))
    pii_mode: str = field(default_factory=lambda: _b("PII_MODE", "mask"))  # block|mask|off
    tracing: bool = field(default_factory=lambda: _b("LANGSMITH_TRACING").lower() == "true")
    langsmith_project: str = field(default_factory=lambda: _b("LANGSMITH_PROJECT", "data-steward"))
    semantic_threshold: float = field(default_factory=lambda: float(_b("SEMANTIC_THRESHOLD", "0.6")))
    canary: str = field(default_factory=lambda: _b("CANARY_TOKEN") or "CNRY-" + secrets.token_hex(8))
    hash_salt: str = field(default_factory=lambda: _b("HASH_SALT", "steward"))
    retry_attempts: int = field(default_factory=lambda: int(_b("RETRY_ATTEMPTS", "3")))
    retry_base_delay: float = field(default_factory=lambda: float(_b("RETRY_BASE_DELAY", "0.5")))

    @property
    def fake(self) -> bool:
        return self.llm_mode == "fake"

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def personas_path(self) -> Path:
        return Path(_b("PERSONAS_PATH") or self.config_dir / "personas.yaml")

    @property
    def skills_dir(self) -> Path:
        return Path(_b("SKILLS_DIR") or self.root / "skills")


def load_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


class Policy:
    def __init__(self, data: dict[str, Any]):
        self.data = data
        self.rules = {r["id"]: r for r in data.get("reglas", [])}
        self.limits = data.get("limites", {})

    @property
    def tools_per_turn(self) -> int:
        return int(self.limits.get("tools_por_turno", 10))

    @property
    def tokens_per_session(self) -> int:
        return int(self.limits.get("tokens_por_sesion", 60000))


class Personas:
    def __init__(self, data: dict[str, Any]):
        self.users = {u["id"]: u for u in data.get("usuarios", [])}
        self.owners = {o["id"]: o for o in data.get("owners", [])}
        self.steward = data.get("steward", {})

    def kind(self, user_id: str, allow_service: bool = False) -> str | None:
        if user_id in self.users:
            return "usuario"
        if user_id in self.owners:
            return "owner"
        if user_id == self.steward.get("id"):
            return "steward"
        if allow_service and user_id in SERVICE_USERS:
            return "servicio"
        return None


def load_policy(settings: Settings) -> Policy:
    return Policy(load_yaml(settings.config_dir / "policy.yaml"))


def load_personas(settings: Settings) -> Personas:
    return Personas(load_yaml(settings.personas_path))
