"""FastMCP server (Streamable HTTP at :8000/mcp) + health + admin endpoints.

Run:  py -m steward_mcp.server      (or the `steward-mcp` script)

Authentication
  - AUTH_MODE=bearer (default, local): every request except /healthz needs `Authorization: Bearer <MCP_TOKEN>`.
    The server refuses to start without MCP_TOKEN (fail closed).
  - AUTH_MODE=none (Cloud Run): deploy with `--no-allow-unauthenticated`. Cloud Run IAM validates the caller's
    Google ID token (roles/run.invoker) *before* the request reaches the container, so the app does not need to.
    Callers (agent_api, Cloud Scheduler) send `Authorization: Bearer <google id token>` with audience = service URL.
"""
from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path
from typing import Annotated, Any

import anyio
import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from pydantic import Field
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .backends import crear_backend
from .catalog import Catalog
from .config import Settings, load_linaje, load_personas, load_policy
from .policy import PolicyEngine
from .search import crear_buscador
from .service import StewardService
from .skills import Skills
from .store import crear_store

log = logging.getLogger("steward_mcp")

INSTRUCTIONS = (
    "Data Steward MCP. Tools to find datasets, describe them, request access and propose "
    "PII/financial classifications over a governed lakehouse. This server does not trust the caller: the "
    "policy engine decides, an owner approves, and a separate role executes. Read resource skill://index first."
)


class BearerAuth:
    """Pure-ASGI bearer middleware (safe for streaming/SSE responses)."""

    def __init__(self, app: ASGIApp, token: str, exempt: tuple[str, ...] = ("/healthz",)):
        self.app = app
        self.expected = f"Bearer {token}".encode()
        self.exempt = exempt

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in self.exempt:
            await self.app(scope, receive, send)
            return
        got = Headers(scope=scope).get("authorization", "").encode()
        if hmac.compare_digest(got, self.expected):
            await self.app(scope, receive, send)
            return
        resp = JSONResponse(
            {"error": {"code": "no_autorizado", "mensaje": "Token invalido o ausente."}},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
        await resp(scope, receive, send)


def build_service(settings: Settings | None = None, **overrides: Any) -> StewardService:
    s = settings or Settings.from_env()
    catalog = overrides.pop("catalog", None) or Catalog.load(s.catalog_path)
    engine = overrides.pop("engine", None) or PolicyEngine(load_policy(s.policy_path))
    personas = overrides.pop("personas", None) or load_personas(s.personas_path)
    lakehouse = overrides.pop("lakehouse", None) or crear_backend(s, catalog)
    store = overrides.pop("store", None) or crear_store(s.database_url)
    buscador = overrides.pop("buscador", None) or crear_buscador(s, catalog)
    linaje = overrides.pop("linaje", None)
    if linaje is None:
        linaje = load_linaje(Path(s.policy_path).parent / "linaje.yaml")
    require_preview = os.environ.get("REQUIRE_PREVIEW", "0") == "1"
    return StewardService(
        s, catalog, engine, personas, lakehouse, store, buscador, linaje=linaje, require_preview=require_preview, **overrides
    )


def _caller(ctx: Context | None) -> str | None:
    """User authenticated by chat_web/agent_api (header X-Steward-User), if forwarded."""
    try:
        return ctx.request_context.request.headers.get("x-steward-user")  # type: ignore[union-attr]
    except Exception:
        return None


def create_app(settings: Settings | None = None, service: StewardService | None = None):
    s = settings or Settings.from_env()
    svc = service or build_service(s)
    skills = Skills(s.skills_dir)
    mcp = FastMCP(
        "data-steward",
        instructions=INSTRUCTIONS,
        host=s.host,
        port=s.port,
        streamable_http_path="/mcp",
        stateless_http=os.environ.get("STATELESS_HTTP", "1") == "1",
        json_response=False,
    )

    async def run(tool: str, args: dict[str, Any], ctx: Context | None) -> dict[str, Any]:
        clean = {k: v for k, v in args.items() if v is not None}
        return await anyio.to_thread.run_sync(lambda: svc.invoke(tool, clean, _caller(ctx)))

    # ---------------------------------------------------------------- tools
    @mcp.tool(
        description=(
            "Search the data catalog by meaning (Spanish or English). Use it first when the user describes data "
            "they need without naming a table. Returns up to `limite` tables with description, layer (capa), "
            "domain, country (pais; 'multi' = several countries, rows carry pais_iso), owner and relevance score. "
            "Only silver and gold tables can be granted; bronze is listed for information but never granted."
        )
    )
    async def buscar_datasets(
        texto: Annotated[str, Field(description="Natural-language description of the data needed")],
        ctx: Context,
        pais: Annotated[str | None, Field(description="Optional ISO country filter: CO, PE, PA, MX or ES")] = None,
        limite: Annotated[int, Field(description="Max results, 1-20")] = 5,
    ) -> dict[str, Any]:
        return await run("buscar_datasets", {"texto": texto, "pais": pais, "limite": limite}, ctx)

    @mcp.tool(
        description=(
            "Describe one table: layer, domain, country, owner and every column with type, description and its "
            "classification tags: pii (no|indirecta|directa) and fin_sensible (no|confidencial|restringido). "
            "Use these tags, not your own guess, to decide what a request exposes. `tabla` is 'database.table'."
        )
    )
    async def describir_tabla(
        tabla: Annotated[str, Field(description="Fully qualified table, e.g. silver_credito.cuentas_tarjeta")],
        ctx: Context,
    ) -> dict[str, Any]:
        return await run("describir_tabla", {"tabla": tabla}, ctx)

    @mcp.tool(
        description=(
            "Profile ONE column from up to 50 sampled rows to help classify it. Returns the detected patterns "
            "(cedula_co, cedula_pa, dni_pe, curp, rfc, nif, nie, email, telefono, pan, cuenta_bancaria, iban) "
            "with counts, and masked examples. Clear values are never returned and must never be requested."
        )
    )
    async def muestrear_columna(
        tabla: Annotated[str, Field(description="Fully qualified table")],
        columna: Annotated[str, Field(description="Column name in that table")],
        ctx: Context,
    ) -> dict[str, Any]:
        return await run("muestrear_columna", {"tabla": tabla, "columna": columna}, ctx)

    @mcp.tool(
        description=(
            "List the grants a user currently holds: table, row filter (e.g. pais_iso = 'PA'), expiry and the "
            "request id that created it. Use it before requesting access to avoid duplicates."
        )
    )
    async def permisos_actuales(
        usuario: Annotated[str, Field(description="User id, e.g. valeria")], ctx: Context
    ) -> dict[str, Any]:
        return await run("permisos_actuales", {"usuario": usuario}, ctx)

    @mcp.tool(
        description=(
            "Check what a user can REALLY read on a table right now (runs a masked LIMIT 5 query as that "
            "user's role). Returns permitido, visible columns, countries visible and masked sample rows. "
            "Use it to confirm an access after a grant, or to explain why access is denied."
        )
    )
    async def verificar_acceso(
        usuario: Annotated[str, Field(description="User id")],
        tabla: Annotated[str, Field(description="Fully qualified table")],
        ctx: Context,
    ) -> dict[str, Any]:
        return await run("verificar_acceso", {"usuario": usuario, "tabla": tabla}, ctx)

    @mcp.tool(
        description=(
            "Request access to tables. TWO STEPS: call first with confirmado=false; you get "
            "estado='requiere_confirmacion' with a summary and the policy rule that applies. Show the summary to "
            "the user and only after their explicit yes call again with the same arguments and confirmado=true, "
            "which persists the request as 'pendiente_owner' (needs the table owner's approval) or 'rechazada'. "
            "The policy engine may shrink the request (shorter plazo_dias, forced country filter, excluded "
            "sensitive columns): always report those adjustments and cite regla_citada (id + text). "
            "You cannot approve or execute anything; the owner decides. Ask the user for a purpose when the "
            "tables contain PII or financial-sensitive columns."
        )
    )
    async def crear_solicitud(
        usuario: Annotated[str, Field(description="Requesting user id (the authenticated user)")],
        tablas: Annotated[list[str], Field(description="Fully qualified tables; all must share one owner")],
        plazo_dias: Annotated[int, Field(description="Days of access, integer 1-365")],
        ctx: Context,
        filtro_pais: Annotated[str | None, Field(description="CO|PE|PA|MX|ES; mandatory for multi-country tables")] = None,
        columnas_excluidas: Annotated[list[str] | None, Field(description="Columns the user does not need")] = None,
        proposito: Annotated[str | None, Field(description="Business purpose, required when PII/financial data")] = None,
        confirmado: Annotated[bool, Field(description="false = preview only; true = persist (after user yes)")] = False,
    ) -> dict[str, Any]:
        return await run(
            "crear_solicitud",
            {
                "usuario": usuario,
                "tablas": tablas,
                "filtro_pais": filtro_pais,
                "columnas_excluidas": columnas_excluidas or [],
                "plazo_dias": plazo_dias,
                "proposito": proposito,
                "confirmado": confirmado,
            },
            ctx,
        )

    @mcp.tool(
        description=(
            "Propose PII / financial classification tags for ONE column. Does not change anything: it creates a "
            "proposal 'pendiente_steward' that the data steward must approve. `confianza` is 0-1; justificacion "
            "must explain the evidence using patterns and masked examples only, never clear values."
        )
    )
    async def proponer_tags(
        tabla: Annotated[str, Field(description="Fully qualified table")],
        columna: Annotated[str, Field(description="Column name")],
        pii: Annotated[str, Field(description="no | indirecta | directa")],
        fin_sensible: Annotated[str, Field(description="no | confidencial | restringido")],
        confianza: Annotated[float, Field(description="Confidence between 0 and 1")],
        justificacion: Annotated[str, Field(description="Short evidence-based reasoning (no clear values)")],
        ctx: Context,
    ) -> dict[str, Any]:
        return await run(
            "proponer_tags",
            {
                "tabla": tabla,
                "columna": columna,
                "pii": pii,
                "fin_sensible": fin_sensible,
                "confianza": confianza,
                "justificacion": justificacion,
            },
            ctx,
        )

    @mcp.tool(
        description=(
            "PRIVILEGED - not for conversational agents. Executes an approved access request: creates the data "
            "cell filter and grants it. Fails unless the request is 'aprobada' and `aprobado_por` is the owner of "
            "the tables. Called by the approval inbox after the owner approves."
        )
    )
    async def ejecutar_grant(
        id_solicitud: Annotated[str, Field(description="Request id")],
        aprobado_por: Annotated[str, Field(description="Owner id who approved, e.g. ow_riesgo")],
        ctx: Context,
    ) -> dict[str, Any]:
        return await run("ejecutar_grant", {"id_solicitud": id_solicitud, "aprobado_por": aprobado_por}, ctx)

    @mcp.tool(
        description=(
            "PRIVILEGED - not for conversational agents. Applies an approved tag proposal (state "
            "'aprobada_steward') to the lakehouse. Fails unless `aprobado_por` is the data steward."
        )
    )
    async def aplicar_tags(
        id_propuesta: Annotated[str, Field(description="Proposal id")],
        aprobado_por: Annotated[str, Field(description="Steward id, e.g. gob_steward")],
        ctx: Context,
    ) -> dict[str, Any]:
        return await run("aplicar_tags", {"id_propuesta": id_propuesta, "aprobado_por": aprobado_por}, ctx)

    # ------------------------------------------------------------ resources
    @mcp.resource("skill://index", name="skill_index", mime_type="text/plain",
                  description="Name and description of every available skill")
    def skill_index() -> str:
        return skills.index()

    @mcp.resource("skill://{nombre}", name="skill", mime_type="text/markdown",
                  description="Full SKILL.md of a skill (load it when its description matches the task)")
    def skill_get(nombre: str) -> str:
        return skills.get(nombre)

    # ------------------------------------------------------- health + admin
    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "version": __version__, "backend": s.backend_mode})

    async def _json(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}

    async def _admin(fn, *a, **kw) -> JSONResponse:
        from .errors import StewardError

        try:
            res = await anyio.to_thread.run_sync(lambda: fn(*a, **kw))
            return JSONResponse(res)
        except StewardError as e:
            return JSONResponse(e.to_dict(), status_code=400)
        except Exception:
            log.exception("admin error")
            return JSONResponse({"error": {"code": "interno", "mensaje": "Error interno."}}, status_code=500)

    @mcp.custom_route("/admin/revocar-vencidos", methods=["POST"])
    async def admin_revocar(_: Request) -> JSONResponse:
        return await _admin(svc.revocar_vencidos)

    @mcp.custom_route("/admin/decidir-solicitud", methods=["POST"])
    async def admin_decidir_solicitud(request: Request) -> JSONResponse:
        b = await _json(request)
        return await _admin(
            svc.decidir_solicitud, str(b.get("id_solicitud", "")), bool(b.get("aprobar")),
            str(b.get("aprobado_por", "")), b.get("comentario"),
        )

    @mcp.custom_route("/admin/decidir-propuesta", methods=["POST"])
    async def admin_decidir_propuesta(request: Request) -> JSONResponse:
        b = await _json(request)
        return await _admin(
            svc.decidir_propuesta, str(b.get("id_propuesta", "")), bool(b.get("aprobar")),
            str(b.get("aprobado_por", "")), b.get("pii"), b.get("fin_sensible"),
        )

    @mcp.custom_route("/admin/solicitudes", methods=["GET"])
    async def admin_solicitudes(request: Request) -> JSONResponse:
        q = request.query_params
        rows = await anyio.to_thread.run_sync(
            lambda: svc.store.listar_solicitudes(q.get("usuario"), q.get("estado"), q.get("owner"))
        )
        return JSONResponse({"solicitudes": _jsonable(rows)})

    @mcp.custom_route("/admin/tablas", methods=["GET"])
    async def admin_tablas(_: Request) -> JSONResponse:
        """Indice del catalogo para la pestana Lakehouse (los tags vivos salen de describir_tabla)."""
        tablas = [
            {"tabla": t.fqn, "capa": t.capa, "dominio": t.dominio, "pais": t.pais, "owner": t.owner,
             "descripcion": t.descripcion}
            for t in svc.catalog.tables()
        ]
        return JSONResponse({"tablas": sorted(tablas, key=lambda x: x["tabla"])})

    @mcp.custom_route("/admin/ficha", methods=["GET"])
    async def admin_ficha(request: Request) -> JSONResponse:
        """Portal del dataset (pestana Lakehouse): ficha, gobierno, accesos vigentes y uso."""
        return await _admin(svc.ficha_tabla, request.query_params.get("tabla", ""))

    @mcp.custom_route("/admin/perfil", methods=["POST"])
    async def admin_perfil(request: Request) -> JSONResponse:
        """Portal del dataset: filas, ultima carga y muestra enmascarada (consulta Athena)."""
        b = await _json(request)
        return await _admin(svc.perfil_tabla, str(b.get("tabla", "")), str(b.get("usuario", "")))

    @mcp.custom_route("/admin/propuestas", methods=["GET"])
    async def admin_propuestas(request: Request) -> JSONResponse:
        rows = await anyio.to_thread.run_sync(lambda: svc.store.listar_propuestas(request.query_params.get("estado")))
        return JSONResponse({"propuestas": _jsonable(rows)})

    app = mcp.streamable_http_app()
    if s.auth_mode == "bearer":
        if not s.mcp_token:
            raise RuntimeError("MCP_TOKEN is required when AUTH_MODE=bearer (or set AUTH_MODE=none behind Cloud Run IAM).")
        app.add_middleware(BearerAuth, token=s.mcp_token)
    app.state.service = svc
    return mcp, app


def _jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from datetime import datetime

    out = []
    for r in rows:
        out.append({k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in r.items()})
    return out


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    s = Settings.from_env()
    _mcp, app = create_app(s)
    uvicorn.run(app, host=s.host, port=s.port, log_level="info")


if __name__ == "__main__":
    main()
