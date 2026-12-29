"""Settings (environment variables per CONTRACTS section 2) and YAML/JSON loaders."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# src/steward_mcp/config.py -> parents[4] is the repository root when running from a checkout.
REPO_ROOT = Path(__file__).resolve().parents[4]

PAISES = ("CO", "PE", "PA", "MX", "ES")


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v


@dataclass
class Settings:
    backend_mode: str = "fake"  # fake | aws
    mcp_token: str | None = None
    auth_mode: str = "bearer"  # bearer | none (none = Cloud Run IAM in front of the service)
    catalog_path: Path = REPO_ROOT / "data" / "catalog" / "catalog.json"
    policy_path: Path = REPO_ROOT / "config" / "policy.yaml"
    personas_path: Path = REPO_ROOT / "config" / "personas.yaml"
    skills_dir: Path = REPO_ROOT / "skills"
    database_url: str | None = None
    qdrant_url: str | None = None
    qdrant_api_key: str | None = None
    qdrant_collection: str = "catalogo"
    dense_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    sparse_model: str = "Qdrant/bm25"
    # AWS
    aws_region: str = "us-east-1"
    reader_role_arn: str | None = None
    executor_role_arn: str | None = None
    sampler_role_arn: str | None = None  # opcional: por defecto arn:aws:iam::<cuenta>:role/steward-sampler
    persona_role_prefix: str | None = None
    athena_workgroup: str = "wg_governance"
    athena_results_s3: str | None = None
    # "sts" -> AssumeRole with ambient credentials; "web_identity" -> AssumeRoleWithWebIdentity
    # using a Google ID token (Cloud Run workload identity federation).
    aws_auth_mode: str = "sts"
    web_identity_audience: str | None = None
    web_identity_token_file: str | None = None
    host: str = "0.0.0.0"
    port: int = 8000
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> Settings:
        s = cls()
        s.backend_mode = (_env("BACKEND_MODE", "fake") or "fake").lower()
        s.mcp_token = _env("MCP_TOKEN")
        s.auth_mode = (_env("AUTH_MODE", "bearer") or "bearer").lower()
        if _env("CATALOG_PATH"):
            s.catalog_path = Path(_env("CATALOG_PATH"))  # type: ignore[arg-type]
        if _env("POLICY_PATH"):
            s.policy_path = Path(_env("POLICY_PATH"))  # type: ignore[arg-type]
        if _env("PERSONAS_PATH"):
            s.personas_path = Path(_env("PERSONAS_PATH"))  # type: ignore[arg-type]
        if _env("SKILLS_DIR"):
            s.skills_dir = Path(_env("SKILLS_DIR"))  # type: ignore[arg-type]
        s.database_url = _env("DATABASE_URL")
        s.qdrant_url = _env("QDRANT_URL")
        s.qdrant_api_key = _env("QDRANT_API_KEY")
        s.aws_region = _env("AWS_REGION", "us-east-1") or "us-east-1"
        s.reader_role_arn = _env("AWS_READER_ROLE_ARN")
        s.executor_role_arn = _env("AWS_EXECUTOR_ROLE_ARN")
        s.sampler_role_arn = _env("AWS_SAMPLER_ROLE_ARN")
        s.persona_role_prefix = _env("AWS_PERSONA_ROLE_PREFIX")
        s.athena_workgroup = _env("ATHENA_WORKGROUP", "wg_governance") or "wg_governance"
        s.athena_results_s3 = _env("ATHENA_RESULTS_S3")
        s.aws_auth_mode = (_env("AWS_AUTH_MODE", "sts") or "sts").lower()
        s.web_identity_audience = _env("AWS_WEB_IDENTITY_AUDIENCE")
        s.web_identity_token_file = _env("AWS_WEB_IDENTITY_TOKEN_FILE")
        s.host = _env("HOST", "0.0.0.0") or "0.0.0.0"
        s.port = int(_env("PORT", "8000") or 8000)
        return s


def load_yaml(path: Path | str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_policy(path: Path | str) -> dict[str, Any]:
    return load_yaml(path)


def load_personas(path: Path | str) -> dict[str, Any]:
    return load_yaml(path)


def load_linaje(path: Path | str) -> dict[str, list[str]]:
    """Linaje declarado (tabla -> tablas de origen). Opcional: sin archivo, el portal no muestra linaje."""
    return (load_yaml(path).get("linaje") or {}) if Path(path).exists() else {}
