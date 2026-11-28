"""Contenedor de dependencias (se construye una vez; los tests inyectan fakes)."""
from __future__ import annotations

import logging
import time
from typing import Any

from .config import Personas, Policy, Settings, load_personas, load_policy
from .guardrails import InputGuardrail, OutputGuardrail
from .hooks import ModelChain, default_hooks
from .llm import LLMClient, make_llm
from .mcp_gateway import MCPGateway, make_gateway
from .pii import PIIScanner
from .storage import MemoryStorage, make_storage
from .tools import ToolExecutor

log = logging.getLogger("steward.deps")


class Deps:
    settings: Settings
    policy: Policy
    personas: Personas
    llm: LLMClient
    mcp: MCPGateway
    storage: MemoryStorage
    pii: PIIScanner
    chain: ModelChain
    guardrails: InputGuardrail
    out_guard: OutputGuardrail
    executor: ToolExecutor
    budget: dict[str, int]
    skills_menu: str = ""
    skills_ts: float = 0.0
    store: Any = None          # langgraph BaseStore (memoria de largo plazo por usuario)
    checkpointer: Any = None
    catalog_tables: frozenset = frozenset()   # nombres db.tabla del catalogo real (MCP /admin/tablas); se reasigna
    catalog_ts: float = 0.0

    async def ensure_catalog_tables(self, ttl: float = 600.0) -> set:
        """Tablas que existen de verdad: el guardrail de salida acepta cualquier tabla real (aunque se haya
        visto en un turno anterior) y sigue bloqueando las inventadas. Si el MCP falla, queda lo ultimo cargado."""
        if self.catalog_tables and time.time() - self.catalog_ts < ttl:
            return self.catalog_tables
        try:
            res = await self.mcp.admin_get("/admin/tablas")
            tablas = frozenset(str(t["tabla"]).lower() for t in (res.get("tablas") or [])
                               if isinstance(t, dict) and t.get("tabla"))
            if tablas:
                self.catalog_tables, self.catalog_ts = tablas, time.time()
        except Exception as e:  # noqa: BLE001
            log.warning("catalogo no disponible para el guardrail de salida (%s)", type(e).__name__)
        return self.catalog_tables

    async def ensure_skills_menu(self, ttl: float = 300.0) -> str:
        if self.skills_menu and time.time() - self.skills_ts < ttl:
            return self.skills_menu
        try:
            self.skills_menu = await self.mcp.read_resource("skill://index")
        except Exception as e:  # noqa: BLE001 - sin MCP, se lee la carpeta local
            log.warning("skill://index no disponible (%s); usando skills locales", type(e).__name__)
            from .fake_mcp import FakeMCP

            try:
                self.skills_menu = await FakeMCP(skills_dir=self.settings.skills_dir).read_resource("skill://index")
            except Exception:  # noqa: BLE001
                self.skills_menu = ""
        self.skills_ts = time.time()
        return self.skills_menu


def build_deps(settings: Settings | None = None, llm: LLMClient | None = None, mcp: MCPGateway | None = None,
               storage: MemoryStorage | None = None, hooks: list | None = None) -> Deps:
    d = Deps()
    d.settings = settings or Settings()
    d.policy = load_policy(d.settings)
    d.personas = load_personas(d.settings)
    d.pii = PIIScanner(d.settings.pii_mode)
    d.storage = storage or make_storage(d.settings)
    d.llm = llm or make_llm(d.settings)
    d.mcp = mcp or make_gateway(d.settings)
    from .fake_mcp import FakeMCP

    if isinstance(d.mcp, FakeMCP) and type(d.storage) is MemoryStorage:
        d.storage.solicitudes, d.storage.propuestas = d.mcp.solicitudes, d.mcp.propuestas  # bandejas ven lo que crea el fake
    d.budget = {}
    d.chain = ModelChain(hooks if hooks is not None else default_hooks(d), d.llm)
    d.guardrails = InputGuardrail(d)
    d.out_guard = OutputGuardrail(d)
    d.executor = ToolExecutor(d)
    return d
