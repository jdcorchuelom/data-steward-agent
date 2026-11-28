"""Errores del cliente MCP (BaseExceptionGroup con un 403) no deben tumbar el proceso."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from steward_agents.mcp_gateway import HttpMCPGateway, MCPUnavailable


def _group_403() -> BaseExceptionGroup:
    req = httpx.Request("POST", "https://steward-mcp.example.run.app/mcp")
    err = httpx.HTTPStatusError("403 Forbidden", request=req, response=httpx.Response(403, request=req))
    return BaseExceptionGroup("unhandled errors in a TaskGroup", [GeneratorExit(), ExceptionGroup("x", [err])])


def test_session_403_becomes_mcp_unavailable(monkeypatch):
    gw = HttpMCPGateway("https://steward-mcp.example.run.app/mcp", "tok")

    async def boom():
        raise _group_403()

    monkeypatch.setattr(gw, "_session", boom)
    with pytest.raises(MCPUnavailable, match="HTTP 403"):
        asyncio.run(gw.read_resource("skill://index"))
    with pytest.raises(MCPUnavailable):
        asyncio.run(gw.call_tool("buscar_catalogo", {"consulta": "ventas"}))


def test_skills_menu_falls_back_to_local_skills_when_mcp_fails(monkeypatch):
    from steward_agents.config import Settings
    from steward_agents.deps import build_deps

    s = Settings()
    s.llm_mode = "fake"
    gw = HttpMCPGateway("https://steward-mcp.example.run.app/mcp", "tok")

    async def boom():
        raise _group_403()

    monkeypatch.setattr(gw, "_session", boom)
    deps = build_deps(settings=s, mcp=gw)
    menu = asyncio.run(deps.ensure_skills_menu())
    assert "clasificacion-pii-latam" in menu
