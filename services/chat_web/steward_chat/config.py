"""Configuración desde variables de entorno y carga de personas."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_PERSONAS = Path(__file__).parent / "personas_default.yaml"


@dataclass
class Settings:
    agent_api_url: str = "http://localhost:8080"
    agent_api_token: str = ""
    agent_api_audience: str = ""  # si se define (Cloud Run privado), se manda un ID token de Google
    docente_user: str = "docente"
    docente_pass_hash: str = ""
    session_secret: str = ""
    personas_path: str = ""
    cookie_secure: bool = False
    session_max_age: int = 8 * 3600
    request_timeout: float = 120.0
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> Settings:
        e = os.environ
        return cls(
            agent_api_url=e.get("AGENT_API_URL", "http://localhost:8080").rstrip("/"),
            agent_api_token=e.get("AGENT_API_TOKEN", ""),
            agent_api_audience=e.get("AGENT_API_AUDIENCE", ""),
            docente_user=e.get("DOCENTE_USER", "docente"),
            docente_pass_hash=e.get("DOCENTE_PASS_HASH", ""),
            session_secret=e.get("SESSION_SECRET", ""),
            personas_path=e.get("PERSONAS_PATH", ""),
            cookie_secure=e.get("COOKIE_SECURE", "false").lower() in ("1", "true", "yes"),
        )


def load_personas(path: str = "") -> dict:
    """Devuelve {'usuarios': [...], 'owners': [...], 'steward': {...}}.

    Si PERSONAS_PATH no existe se usa la copia embebida (la imagen Docker no incluye config/).
    """
    p = Path(path) if path else DEFAULT_PERSONAS
    if not p.is_file():
        p = DEFAULT_PERSONAS
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    return {
        "usuarios": data.get("usuarios", []),
        "owners": data.get("owners", []),
        "steward": data.get("steward", {}),
    }


def persona_index(personas: dict) -> dict[str, dict]:
    """id -> {id, nombre, tipo, detalle}."""
    idx: dict[str, dict] = {}
    for u in personas["usuarios"]:
        idx[u["id"]] = {
            "id": u["id"],
            "nombre": u["nombre"],
            "tipo": "usuario",
            "detalle": f"{u.get('rol', '')} · {u.get('area', '')} · {','.join(u.get('paises', []))}",
        }
    seen = set()
    for o in personas["owners"]:
        idx[o["id"]] = {
            "id": o["id"],
            "nombre": f"{o['nombre']} ({o['id']})",
            "tipo": "owner",
            "detalle": "owner de datos",
        }
        seen.add(o["id"])
    s = personas.get("steward")
    if s:
        idx[s["id"]] = {"id": s["id"], "nombre": s["nombre"], "tipo": "steward", "detalle": "data steward"}
    return idx
