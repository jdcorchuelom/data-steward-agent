"""Definiciones de herramientas (schemas strict), filtro por especialista y ejecutor.

- Las herramientas MCP privilegiadas (ejecutar_grant, aplicar_tags) NO están en ningún filtro: solo los
  endpoints de bandeja las llaman (ver bandeja.py).
- `usuario` nunca lo decide el modelo: se elimina del schema y el ejecutor lo inyecta desde la sesión autenticada.
- `confirmado` tampoco lo decide el modelo: solo es true si el usuario confirmó en ESTE turno y hay un pendiente;
  en ese caso se reenvían exactamente los argumentos resumidos antes.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .guardrails import TABLE_RX
from .storage import sha256
from .tracing import tracing_on

PAISES = ["CO", "PE", "PA", "MX", "ES"]
TABLA = {"type": "string", "description": "Nombre calificado base_de_datos.tabla, p. ej. silver_clientes.clientes"}
def NULL_STR(enum=None):
    return {"anyOf": [({"type": "string", "enum": enum} if enum else {"type": "string"}), {"type": "null"}]}

LOCAL_TOOLS = {"load_skill", "abrir_ticket"}
PRIVILEGED_TOOLS = {"ejecutar_grant", "aplicar_tags"}  # nunca visibles para un agente

TOOL_DEFS: dict[str, dict[str, Any]] = {
    "buscar_datasets": {
        "description": "Busca tablas en el catálogo por texto libre y, opcionalmente, por país.",
        "properties": {"texto": {"type": "string"}, "pais": NULL_STR(PAISES), "limite": {"type": "integer"}},
        "required": ["texto", "pais", "limite"]},
    "describir_tabla": {
        "description": "Describe una tabla: capa, dominio, país, owner y columnas con sus etiquetas pii/fin_sensible.",
        "properties": {"tabla": TABLA}, "required": ["tabla"]},
    "muestrear_columna": {
        "description": "Muestrea 50 valores de una columna y devuelve patrones detectados y ejemplos ENMASCARADOS (nunca valores en claro).",
        "properties": {"tabla": TABLA, "columna": {"type": "string"}}, "required": ["tabla", "columna"]},
    "permisos_actuales": {
        "description": "Lista los permisos vigentes del usuario autenticado.",
        "properties": {}, "required": []},
    "verificar_acceso": {
        "description": "Verifica con datos enmascarados qué puede ver hoy el usuario autenticado en una tabla.",
        "properties": {"tabla": TABLA}, "required": ["tabla"]},
    "crear_solicitud": {
        "description": ("Crea una solicitud de acceso para el usuario autenticado. Se debe llamar primero con confirmado=false "
                        "(devuelve un resumen para confirmar). La confirmación real la determina el sistema, no tú."),
        "properties": {
            "tablas": {"type": "array", "items": TABLA},
            "filtro_pais": NULL_STR(PAISES),
            "columnas_excluidas": {"type": "array", "items": {"type": "string"}},
            "plazo_dias": {"type": "integer"},
            "proposito": NULL_STR(),
            "confirmado": {"type": "boolean"}},
        "required": ["tablas", "filtro_pais", "columnas_excluidas", "plazo_dias", "proposito", "confirmado"]},
    "proponer_tags": {
        "description": "Propone las etiquetas LF-Tag de una columna; queda pendiente de aprobación del steward.",
        "properties": {"tabla": TABLA, "columna": {"type": "string"},
                       "pii": {"type": "string", "enum": ["no", "indirecta", "directa"]},
                       "fin_sensible": {"type": "string", "enum": ["no", "confidencial", "restringido"]},
                       "confianza": {"type": "number"}, "justificacion": {"type": "string"}},
        "required": ["tabla", "columna", "pii", "fin_sensible", "confianza", "justificacion"]},
    "load_skill": {
        "description": "Carga las instrucciones completas de una skill (nombre del menú de skills).",
        "properties": {"nombre": {"type": "string"}}, "required": ["nombre"]},
    "abrir_ticket": {
        "description": "Abre un ticket de soporte para el equipo de gobierno de datos.",
        "properties": {"resumen": {"type": "string"}}, "required": ["resumen"]},
}

AGENT_TOOLS: dict[str, list[str]] = {
    "catalogo": ["buscar_datasets", "describir_tabla", "load_skill"],
    "acceso": ["buscar_datasets", "describir_tabla", "permisos_actuales", "crear_solicitud", "verificar_acceso", "load_skill"],
    "clasificador": ["describir_tabla", "muestrear_columna", "proponer_tags", "load_skill"],
    "soporte": ["abrir_ticket"],
}
USER_INJECTED = {"permisos_actuales": "usuario", "verificar_acceso": "usuario", "crear_solicitud": "usuario"}


def tool_schemas(agent: str) -> list[dict[str, Any]]:
    out = []
    for name in AGENT_TOOLS[agent]:
        d = TOOL_DEFS[name]
        out.append({"name": name, "description": d["description"], "strict": True,
                    "input_schema": {"type": "object", "properties": d["properties"], "required": d["required"],
                                     "additionalProperties": False}})
    return out


def err(code: str, msg: str) -> dict:
    return {"error": {"code": code, "mensaje": msg}}


_NAME_RX = re.compile(r"^[a-z0-9_]+$")
_TABLE_ARG_RX = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


class ToolExecutor:
    def __init__(self, deps):
        self.deps = deps

    def allowed(self, agent: str) -> set[str]:
        return set(AGENT_TOOLS.get(agent, []))

    async def _call_mcp_traced(self, name: str, args: dict[str, Any]) -> dict:
        """Llamada MCP como paso propio en LangSmith (latencia por herramienta). Privacidad: solo el nombre, la
        tabla, los nombres de los argumentos y el resultado (ok / código de error), nunca los valores."""
        if not tracing_on():
            return await self.deps.mcp.call_tool(name, args)
        import langsmith

        meta = {"args": sorted(args), "tabla": args.get("tabla") or args.get("tablas")}
        async with langsmith.trace(f"tool:{name}", run_type="tool", inputs=meta) as rt:
            res = await self.deps.mcp.call_tool(name, args)
            err_code = res.get("error", {}).get("code") if isinstance(res, dict) and isinstance(res.get("error"), dict) else None
            rt.end(outputs={"resultado": err_code or "ok"})
            return res

    async def execute(self, agent: str, name: str, args: dict[str, Any], run) -> dict:
        d = self.deps
        if name in PRIVILEGED_TOOLS or name not in self.allowed(agent):
            await d.storage.audit("tool_denied", run.usuario, run.trace_id, sha256(name), None, {"tool": name, "agente": agent})
            return err("herramienta_no_permitida", f"La herramienta {name} no está disponible para este agente.")
        if run.tool_calls >= d.policy.tools_per_turn:
            return err("limite_herramientas", "Se alcanzó el máximo de herramientas por turno; responde con lo que ya tienes.")
        run.tool_calls += 1
        args = dict(args) if isinstance(args, dict) else args
        if name == "crear_solicitud" and run.confirm_turn and run.pending:
            args = dict(run.pending["args"])               # exactamente lo que se resumió al usuario
            args["confirmado"] = True
        elif name == "crear_solicitud" and isinstance(args, dict):
            args["confirmado"] = False
        bad = _validate_args(name, args)
        if bad:
            return err("argumentos_invalidos", bad)
        if name in USER_INJECTED:
            args[USER_INJECTED[name]] = run.usuario        # la identidad viene de la sesión, no del modelo
        await run.send({"type": "tool_start", "tool": name, "args": args})
        if name == "load_skill":
            res = await self._load_skill(args["nombre"], run)
        elif name == "abrir_ticket":
            tid = await d.storage.open_ticket(run.usuario, args["resumen"][:500], run.trace_id, "gobierno_datos")
            res = {"ticket": tid, "estado": "abierto"}
        else:
            try:
                res = await self._call_mcp_traced(name, args)
            except Exception as e:  # noqa: BLE001
                res = err("mcp_no_disponible", f"No pude consultar el catálogo ({type(e).__name__}).")
        await d.storage.audit("tool_call", run.usuario, run.trace_id, sha256(json.dumps(args, sort_keys=True, default=str)),
                              None, {"tool": name, "agente": agent})
        res, finding = d.guardrails.scan_tool_result(name, res)
        if finding:
            run.guardrail.update({"layer": "herramienta", "blocked": False, "tool_blocked": True})
            await d.storage.audit("guardrail_block", run.usuario, run.trace_id, sha256(name), "herramienta", finding)
            await run.send({"type": "guardrail", "capa": "herramienta", "accion": "bloquear"})
        run.seen_tables |= set(TABLE_RX.findall(json.dumps(res, ensure_ascii=False).lower()))
        if name == "crear_solicitud" and isinstance(res, dict) and "error" not in res:
            await self._after_crear(args, res, run)
        await run.send({"type": "tool_end", "tool": name,
                        "resultado": {"skill": args["nombre"]} if name == "load_skill" and "error" not in res else res})
        return res

    async def _after_crear(self, args: dict, res: dict, run) -> None:
        estado = res.get("estado")
        if estado == "requiere_confirmacion":
            # El codigo decide: los ajustes de la politica (p. ej. plazo 180 -> 90 por R04) reemplazan lo que
            # propuso el LLM, tanto en lo que confirma el usuario como en lo que se envia al confirmar.
            base = {k: v for k, v in args.items() if k not in ("usuario", "confirmado")}
            ajustes = {k: v for k, v in (res.get("ajustes") or {}).items() if v is not None and k in base}
            efectivos = base | ajustes
            run.new_pending = {"args": efectivos | {"confirmado": False}, "resumen": res.get("resumen", "")}
            await run.send({"type": "confirmacion", "resumen": res.get("resumen", ""),
                            "args": efectivos | ({"regla_citada": res["regla_citada"]} if res.get("regla_citada") else {})
                            | ({"ajustado_por_politica": sorted(ajustes)} if ajustes else {})})
        elif estado in ("pendiente_owner", "rechazada"):
            run.clear_pending = True
            if estado == "pendiente_owner":
                run.solicitud_id = res.get("id_solicitud")

    async def _load_skill(self, nombre: str, run) -> dict:
        d = self.deps
        if not _NAME_RX.fullmatch(nombre.replace("-", "_")):
            return err("skill_invalida", "Nombre de skill inválido.")
        await run.send({"type": "skill", "nombre": nombre})
        try:
            txt = await d.mcp.read_resource(f"skill://{nombre}")
        except Exception:  # noqa: BLE001
            p = Path(d.settings.skills_dir) / nombre / "SKILL.md"
            if not p.exists():
                return err("skill_no_encontrada", f"No existe la skill {nombre}.")
            txt = p.read_text(encoding="utf-8")
        return {"skill": nombre, "contenido": txt}


def _validate_args(name: str, args: dict) -> str | None:
    if not isinstance(args, dict):
        return "argumentos no son un objeto"
    for key in ("tabla",):
        if key in args and not _TABLE_ARG_RX.fullmatch(str(args[key])):
            return "tabla debe tener el formato base_de_datos.tabla en minúsculas"
    if name == "crear_solicitud":
        ts = args.get("tablas")
        if not isinstance(ts, list) or not ts or not all(isinstance(t, str) and _TABLE_ARG_RX.fullmatch(t) for t in ts):
            return "tablas debe ser una lista no vacía de base_de_datos.tabla"
        if not isinstance(args.get("plazo_dias"), int) or args["plazo_dias"] <= 0:
            return "plazo_dias debe ser un entero positivo"
    if name == "muestrear_columna" and not _NAME_RX.fullmatch(str(args.get("columna", "")).lower()):
        return "columna inválida"
    return None
