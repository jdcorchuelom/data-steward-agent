from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from steward_mcp.backends.fake import FakeLakehouse
from steward_mcp.catalog import Catalog
from steward_mcp.config import REPO_ROOT, Settings, load_personas, load_policy
from steward_mcp.policy import PolicyEngine
from steward_mcp.search import BM25Buscador
from steward_mcp.server import build_service
from steward_mcp.store import MemoryStore

FIXTURE = Path(__file__).parent / "fixtures" / "catalog.json"


@pytest.fixture(scope="session")
def catalog() -> Catalog:
    return Catalog.load(FIXTURE)


@pytest.fixture(scope="session")
def policy() -> dict:
    return load_policy(REPO_ROOT / "config" / "policy.yaml")


@pytest.fixture(scope="session")
def engine(policy) -> PolicyEngine:
    return PolicyEngine(policy)


@pytest.fixture(scope="session")
def personas() -> dict:
    return load_personas(REPO_ROOT / "config" / "personas.yaml")


@pytest.fixture()
def users(personas) -> dict:
    return {u["id"]: u for u in personas["usuarios"]}


@pytest.fixture()
def settings(tmp_path) -> Settings:
    s = Settings()
    s.backend_mode = "fake"
    s.mcp_token = "test-token"
    s.catalog_path = FIXTURE
    s.policy_path = REPO_ROOT / "config" / "policy.yaml"
    s.personas_path = REPO_ROOT / "config" / "personas.yaml"
    s.skills_dir = tmp_path / "skills"
    s.host = "127.0.0.1"
    return s


@pytest.fixture()
def service(settings, catalog, engine, personas):
    buscador = BM25Buscador()
    buscador.indexar(catalog)
    return build_service(
        settings,
        catalog=catalog,
        engine=engine,
        personas=personas,
        lakehouse=FakeLakehouse(catalog),
        store=MemoryStore(),
        buscador=buscador,
    )
