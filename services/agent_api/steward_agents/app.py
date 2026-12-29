"""FastAPI: endpoints de CONTRACTS §6. Servicio a servicio: header X-Service-Token (AGENT_API_TOKEN)."""
from __future__ import annotations

import contextlib
import hmac
import json
import logging
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi import Path as FPath
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import bandeja
from .deps import Deps, build_deps
from .mcp_gateway import MCPUnavailable
from .service import ChatService, ClasificacionNoDisponible

log = logging.getLogger("steward.api")


class ChatIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    usuario: str | None = None
    mensaje: str = Field(min_length=1, max_length=4000)


class ClasificarIn(BaseModel):
    tabla: str = Field(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")
    columna: str = Field(pattern=r"^[A-Za-z0-9_]+$", max_length=128)


class FeedbackIn(BaseModel):
    trace_id: str
    usuario: str | None = None
    ok: bool
    comentario: str | None = Field(default=None, max_length=1000)


class OwnerDecisionIn(BaseModel):
    id_solicitud: str
    aprobar: bool
    comentario: str | None = Field(default=None, max_length=1000)


class StewardDecisionIn(BaseModel):
    id_propuesta: str
    aprobar: bool
    pii: Literal["no", "indirecta", "directa"] | None = None
    fin_sensible: Literal["no", "confidencial", "restringido"] | None = None


class ProbarIn(BaseModel):
    tabla: str = Field(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")


class TicketCloseIn(BaseModel):
    id_ticket: str = Field(pattern=r"^TKT-[A-Z0-9]{5,12}$")
    nota: str | None = Field(default=None, max_length=1000)


def sse(ev: dict) -> str:
    return f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"


def create_app(deps: Deps | None = None) -> FastAPI:
    deps = deps or build_deps()
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore

    if deps.checkpointer is None:
        deps.checkpointer = MemorySaver()
    if deps.store is None:
        deps.store = InMemoryStore()
    service = ChatService(deps)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        stack = contextlib.AsyncExitStack()
        if deps.settings.database_url:
            try:
                from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
                from langgraph.store.postgres.aio import AsyncPostgresStore
                from psycopg.rows import dict_row
                from psycopg_pool import AsyncConnectionPool

                # Pool en vez de una conexion fija: Neon cierra las conexiones inactivas (scale-to-zero) y
                # la siguiente consulta fallaba con "SSL connection has been closed unexpectedly".
                # check_connection valida cada conexion antes de prestarla; prepare_threshold=None por el
                # pooler (PgBouncer) de Neon.
                pool = AsyncConnectionPool(
                    deps.settings.database_url, min_size=0, max_size=5, max_idle=120, open=False,
                    check=AsyncConnectionPool.check_connection,
                    kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
                )
                await pool.open()
                stack.push_async_callback(pool.close)
                saver = AsyncPostgresSaver(pool)
                await saver.setup()
                store = AsyncPostgresStore(pool)
                await store.setup()
                deps.checkpointer, deps.store = saver, store
                service.rebuild()
                log.info("checkpointer y memoria en Postgres")
            except Exception as e:  # noqa: BLE001
                log.warning("Postgres no disponible para checkpointer (%s); se usa memoria", type(e).__name__)
        await deps.ensure_skills_menu()
        try:
            yield
        finally:
            await stack.aclose()

    app = FastAPI(title="Data Steward Agent API", version="0.1.0", lifespan=lifespan)
    app.state.deps = deps
    app.state.service = service

    def authenticate(allow_service: bool = False):
        def dep(x_steward_user: str | None = Header(default=None), x_service_token: str | None = Header(default=None)) -> tuple[str, str]:
            tok = deps.settings.agent_api_token
            if tok and not hmac.compare_digest(tok, x_service_token or ""):
                raise HTTPException(401, "token de servicio inválido")
            if not x_steward_user:
                raise HTTPException(401, "falta X-Steward-User")
            kind = deps.personas.kind(x_steward_user, allow_service=allow_service)
            if not kind:
                raise HTTPException(403, "usuario desconocido")
            return x_steward_user, kind
        return dep

    auth_any = authenticate()
    auth_service = authenticate(allow_service=True)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.post("/v1/chat")
    async def chat(body: ChatIn, who=Depends(auth_any)):
        user, kind = who
        if kind != "usuario":
            raise HTTPException(403, "solo los usuarios consumidores pueden usar el chat")
        if body.usuario and body.usuario != user:
            raise HTTPException(403, "el usuario del cuerpo no coincide con el autenticado")

        async def gen():
            async for ev in service.stream_chat(user, body.session_id, body.mensaje):
                yield sse(ev)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/v1/clasificar")
    async def clasificar(body: ClasificarIn, who=Depends(auth_service)):
        user, _ = who
        try:
            res, trace_id, costo = await service.clasificar(user, body.tabla, body.columna)
        except ClasificacionNoDisponible as e:
            # 503 + Retry-After: el pipeline reintenta; nunca se asume "no es PII".
            return JSONResponse({"error": {"code": "clasificacion_no_disponible",
                                           "mensaje": "No se pudo clasificar ahora; reintenta en un minuto."}},
                                status_code=503, headers={"X-Trace-Id": e.trace_id, "Retry-After": "60"})
        return JSONResponse(res, headers={"X-Trace-Id": trace_id, "X-Costo-Usd": f"{costo:.6f}"})

    @app.post("/v1/feedback")
    async def feedback(body: FeedbackIn, who=Depends(auth_any)):
        user, _ = who
        if body.usuario and body.usuario != user:
            raise HTTPException(403, "el usuario del cuerpo no coincide con el autenticado")
        await deps.storage.add_feedback(body.trace_id, user, body.ok, body.comentario)
        from .tracing import tracing_on

        if tracing_on():
            try:
                from langsmith import Client

                Client().create_feedback(run_id=body.trace_id, key="usuario_ok", score=1.0 if body.ok else 0.0,
                                         comment=body.comentario)
            except Exception:  # noqa: BLE001
                log.warning("no se pudo enviar feedback a LangSmith")
        return {"ok": True}

    def require_owner(owner_id: str, who) -> str:
        user, kind = who
        if kind != "owner" or user != owner_id:
            raise HTTPException(403, "solo el owner puede ver y decidir su bandeja")
        return user

    def require_steward(who) -> str:
        user, kind = who
        if kind != "steward":
            raise HTTPException(403, "solo el steward puede usar esta bandeja")
        return user

    @app.get("/v1/bandeja/owner/{owner_id}")
    async def owner_inbox(owner_id: str, who=Depends(auth_any)):
        require_owner(owner_id, who)
        return await bandeja.owner_list(deps, owner_id)

    @app.post("/v1/bandeja/owner/{owner_id}/decidir")
    async def owner_decide(owner_id: str, body: OwnerDecisionIn, who=Depends(auth_any)):
        user = require_owner(owner_id, who)
        return await bandeja.owner_decide(deps, user, body.id_solicitud, body.aprobar, body.comentario)

    @app.get("/v1/bandeja/steward")
    async def steward_inbox(who=Depends(auth_any)):
        require_steward(who)
        return await bandeja.steward_list(deps)

    @app.post("/v1/bandeja/steward/decidir")
    async def steward_decide(body: StewardDecisionIn, who=Depends(auth_any)):
        user = require_steward(who)
        return await bandeja.steward_decide(deps, user, body.id_propuesta, body.aprobar, body.pii, body.fin_sensible)

    # ------------------------------------------------ Lakehouse (solo lectura, sin LLM)
    # Evidencia del estado real en AWS para quien no tiene consola: tags vivos de Lake Formation,
    # grants vigentes y un SELECT en Athena con el rol IAM de la persona.
    async def mcp_or_502(coro):
        try:
            res = await coro
        except MCPUnavailable as e:
            raise HTTPException(502, f"MCP no disponible: {e}") from e
        if isinstance(res, dict) and isinstance(res.get("error"), dict):
            code = res["error"].get("code", "")
            raise HTTPException(404 if "no_existe" in code or "no_encontrada" in code else 400, res["error"].get("mensaje", code))
        return res

    @app.get("/v1/lakehouse/tablas")
    async def lakehouse_tablas(who=Depends(auth_any)):
        return await mcp_or_502(deps.mcp.admin_get("/admin/tablas"))

    @app.get("/v1/lakehouse/tabla/{tabla}")
    async def lakehouse_tabla(tabla: str = FPath(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$"), who=Depends(auth_any)):
        return await mcp_or_502(deps.mcp.call_tool("describir_tabla", {"tabla": tabla}))

    @app.get("/v1/lakehouse/ficha/{tabla}")
    async def lakehouse_ficha(tabla: str = FPath(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$"), who=Depends(auth_any)):
        """Portal del dataset: ficha, gobierno, accesos vigentes y uso (sin LLM)."""
        return await mcp_or_502(deps.mcp.admin_get("/admin/ficha", {"tabla": tabla}))

    @app.post("/v1/lakehouse/perfil")
    async def lakehouse_perfil(body: ProbarIn, who=Depends(auth_any)):
        """Filas, ultima carga y muestra enmascarada (consulta Athena; sin LLM)."""
        return await mcp_or_502(deps.mcp.admin_post("/admin/perfil", {"tabla": body.tabla, "usuario": who[0]}))

    def require_usuario(who) -> str:
        user, kind = who
        if kind != "usuario":
            raise HTTPException(403, "solo los usuarios de datos tienen rol persona-* en AWS")
        return user

    @app.get("/v1/lakehouse/mis-permisos")
    async def lakehouse_permisos(who=Depends(auth_any)):
        user = require_usuario(who)
        return await mcp_or_502(deps.mcp.call_tool("permisos_actuales", {"usuario": user}))

    @app.post("/v1/lakehouse/probar")
    async def lakehouse_probar(body: ProbarIn, who=Depends(auth_any)):
        user = require_usuario(who)
        res = await mcp_or_502(deps.mcp.call_tool("verificar_acceso", {"usuario": user, "tabla": body.tabla}))
        await deps.storage.audit("lakehouse_probar", user, None, None, None,
                                 {"tabla": body.tabla, "permitido": bool(res.get("permitido"))})
        db, name = body.tabla.split(".", 1)
        return {**res, "consulta": f'SELECT * FROM "{db}"."{name}" LIMIT 5', "rol": f"persona-{user}"}

    @app.get("/v1/bandeja/steward/tickets")
    async def steward_tickets(estado: Literal["abierto", "cerrado", "todos"] = "abierto", who=Depends(auth_any)):
        require_steward(who)
        tickets = await deps.storage.list_tickets(None if estado == "todos" else estado)
        return {"tickets": tickets}

    @app.post("/v1/bandeja/steward/tickets/cerrar")
    async def steward_close_ticket(body: TicketCloseIn, who=Depends(auth_any)):
        user = require_steward(who)
        if not await deps.storage.close_ticket(body.id_ticket, user, body.nota):
            raise HTTPException(404, "ticket no encontrado o ya cerrado")
        return {"id_ticket": body.id_ticket, "estado": "cerrado"}

    return app


def app_factory() -> FastAPI:
    """Para `uvicorn steward_agents.app:app_factory --factory`."""
    return create_app()
