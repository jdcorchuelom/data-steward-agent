"""Cliente MCP (SDK oficial `mcp`, Streamable HTTP) y endpoints /admin del servidor MCP.

Interfaz (`MCPGateway`):
  - call_tool(name, args) -> dict y read_resource(uri) -> str  (transporte MCP)
  - admin_get(path, params) / admin_post(path, body) -> dict   (rutas HTTP /admin/* del MCP: bandejas de owner y steward;
    el servidor MCP es el unico dueno del estado de solicitudes y propuestas)

Autenticacion hacia el MCP: local `Authorization: Bearer MCP_TOKEN`; en Cloud Run (MCP_AUDIENCE definido)
`Authorization: Bearer <ID token de Google>` y el MCP corre con AUTH_MODE=none detras de IAM.
Se abre una sesion por llamada: simple y robusto ante reinicios del servidor (el costo es un handshake).
"""
from __future__ import annotations

import json
import time
from typing import Any, Protocol

import httpx

from .runctx import current_run

METADATA_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"


class MCPUnavailable(Exception):
    """El servidor MCP no respondio (HTTP 4xx/5xx, red, timeout)."""


def _describe(eg: BaseException) -> str:
    """Primer error util dentro de un (Base)ExceptionGroup anidado, p. ej. 'HTTP 403 ...'."""
    stack = [eg]
    while stack:
        e = stack.pop(0)
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        elif isinstance(e, httpx.HTTPStatusError):
            return f"HTTP {e.response.status_code} desde {e.request.url}"
        elif isinstance(e, (httpx.HTTPError, OSError)):
            return f"{type(e).__name__}: {str(e)[:200]}"
    return f"{type(eg).__name__}: {str(eg)[:200]}"


class MCPGateway(Protocol):
    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]: ...
    async def read_resource(self, uri: str) -> str: ...
    async def admin_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]: ...
    async def admin_post(self, path: str, body: dict[str, Any]) -> dict[str, Any]: ...


class HttpMCPGateway:
    def __init__(self, url: str, token: str, timeout: float = 30.0, audience: str = ""):
        self.url, self.token, self.timeout, self.audience = url, token, timeout, audience
        base = url.rstrip("/")
        self.base = base[:-4] if base.endswith("/mcp") else base
        self._idt: str | None = None
        self._idt_exp = 0.0

    async def _id_token(self) -> str:
        if self._idt and time.monotonic() < self._idt_exp:
            return self._idt
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(METADATA_URL, params={"audience": self.audience}, headers={"Metadata-Flavor": "Google"})
            r.raise_for_status()
        self._idt, self._idt_exp = r.text.strip(), time.monotonic() + 3000
        return self._idt

    async def _headers(self) -> dict[str, str]:
        h: dict[str, str] = {}
        if self.audience:
            h["Authorization"] = f"Bearer {await self._id_token()}"
        elif self.token:
            h["Authorization"] = f"Bearer {self.token}"
        run = current_run.get()
        if run is not None and run.usuario and run.usuario != "anon":
            h["X-Steward-User"] = run.usuario        # el MCP lo usa para rate limit y cruza con el argumento `usuario`
        return h

    async def _session(self):
        from contextlib import AsyncExitStack

        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        stack = AsyncExitStack()
        r, w, _ = await stack.enter_async_context(
            streamablehttp_client(self.url, headers=await self._headers(), timeout=self.timeout))
        s = await stack.enter_async_context(ClientSession(r, w))
        await s.initialize()
        return stack, s

    async def _with_session(self, fn):
        """Ejecuta fn(session). El cliente MCP envuelve los errores HTTP (403, timeouts) en un
        BaseExceptionGroup, que no hereda de Exception: aqui se convierte en MCPUnavailable."""
        try:
            stack, s = await self._session()
            try:
                return await fn(s)
            finally:
                await stack.aclose()
        except BaseExceptionGroup as eg:  # noqa: B036
            raise MCPUnavailable(_describe(eg)) from eg
        except (httpx.HTTPError, OSError, RuntimeError) as e:
            raise MCPUnavailable(f"{type(e).__name__}: {str(e)[:200]}") from e

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        res = await self._with_session(lambda s: s.call_tool(name, args))
        sc = getattr(res, "structuredContent", None)
        if isinstance(sc, dict) and sc:
            return sc.get("result", sc) if set(sc) == {"result"} and isinstance(sc["result"], dict) else sc
        text = "".join(getattr(c, "text", "") for c in res.content)
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = {"error": {"code": "respuesta_no_json", "mensaje": text[:300]}}
        if res.isError and "error" not in data:
            data = {"error": {"code": "mcp_error", "mensaje": text[:300]}}
        return data

    async def read_resource(self, uri: str) -> str:
        res = await self._with_session(lambda s: s.read_resource(uri))
        return "".join(getattr(c, "text", "") for c in res.contents)

    async def _admin(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        h = await self._headers()
        h.pop("X-Steward-User", None)
        async with httpx.AsyncClient(timeout=self.timeout) as c:
            r = await c.request(method, self.base + path, headers=h, **kw)
        try:
            data = r.json()
        except ValueError:
            data = {"error": {"code": "respuesta_no_json", "mensaje": r.text[:300]}}
        if r.status_code >= 400 and "error" not in data:
            data = {"error": {"code": f"http_{r.status_code}", "mensaje": r.text[:300]}}
        return data

    async def admin_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self._admin("GET", path, params={k: v for k, v in (params or {}).items() if v is not None})

    async def admin_post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return await self._admin("POST", path, json=body)


def make_gateway(settings) -> MCPGateway:
    if settings.mcp_url:
        return HttpMCPGateway(settings.mcp_url, settings.mcp_token, audience=settings.mcp_audience)
    from .fake_mcp import FakeMCP

    return FakeMCP(skills_dir=settings.skills_dir)
