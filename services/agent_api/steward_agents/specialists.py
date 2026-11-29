"""Especialistas: bucle manual de tool use con el SDK de Anthropic (a través de la cadena de hooks)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .prompts import REVIEW_SCHEMA, ROUTE_SCHEMA, stable_prompt, volatile_context
from .tools import tool_schemas
from .tracing import tag_current, traced

EFFORT = {"supervisor": "low", "catalogo": "low", "acceso": "medium", "clasificador": "medium", "soporte": "low", "revisor": "medium"}
MAX_ITER = 12


def model_for(deps, agent: str) -> str:
    s = deps.settings
    return s.model_smart if agent in ("supervisor", "acceso", "revisor") else s.model_fast


@dataclass
class SpecResult:
    text: str
    refusal: bool = False
    truncated: bool = False
    tool_trace: list[dict] = field(default_factory=list)


def _system(deps, agent: str, run, perfil: dict, memoria: dict) -> list[dict]:
    stable = stable_prompt(agent, deps.settings.canary, deps.policy.tools_per_turn, deps.skills_menu)
    vol = volatile_context(run.usuario, perfil, memoria, run.confirm_turn, run.signals)
    # Las tablas de las solicitudes previas (memoria del sistema, no del modelo) son referencias verificadas
    # para el guardrail de salida: el agente puede mencionarlas sin volver a buscarlas.
    for p in (memoria.get("solicitudes") or []):
        run.seen_tables |= {t.lower() for t in p.get("tablas", []) if isinstance(t, str)}
    return [{"type": "text", "text": stable}, {"type": "text", "text": vol, "volatile": True}]


@traced("especialista")
async def run_specialist(deps, agent: str, run, mensaje: str, historial: list[dict], perfil: dict, memoria: dict) -> SpecResult:
    run.agente = agent
    tag_current({"agente": agent, "modelo": model_for(deps, agent)}, [agent])
    system = _system(deps, agent, run, perfil, memoria)
    tools = tool_schemas(agent)
    messages: list[dict[str, Any]] = [{"role": m["rol"], "content": m["contenido"]} for m in historial[-8:]]
    messages.append({"role": "user", "content": mensaje})
    trace: list[dict] = []
    for _ in range(MAX_ITER):
        req = {"model": model_for(deps, agent), "max_tokens": 1500, "system": system, "messages": messages,
               "tools": tools, "output_config": {"effort": EFFORT[agent]}}
        resp, _ctx = await deps.chain.call(req, agent, run)
        if resp.stop_reason == "refusal":
            return SpecResult("No puedo ayudarte con esa solicitud. Si crees que es un error, abre un ticket de soporte.",
                              refusal=True, tool_trace=trace)
        uses = resp.tool_uses
        if not uses:
            txt = resp.text.strip()
            trunc = resp.stop_reason == "max_tokens"
            if trunc:
                txt += "\n\n(La respuesta se truncó; pídeme que continúe si falta algo.)"
            return SpecResult(txt, truncated=trunc, tool_trace=trace)
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for u in uses:  # TODOS los tool_result van en UN solo mensaje de usuario
            res = await deps.executor.execute(agent, u["name"], u.get("input") or {}, run)
            trace.append({"tool": u["name"], "ok": "error" not in res})
            results.append({"type": "tool_result", "tool_use_id": u["id"],
                            "content": json.dumps(res, ensure_ascii=False), **({"is_error": True} if "error" in res else {})})
        messages.append({"role": "user", "content": results})
    return SpecResult("No logré completar la gestión en el límite de pasos. Abrí la consulta para revisión; intenta reformularla.",
                      tool_trace=trace)


async def route(deps, run, mensaje: str, historial: list[dict], perfil: dict, memoria: dict) -> tuple[str, str]:
    system = _system(deps, "supervisor", run, perfil, memoria)
    msgs = [{"role": m["rol"], "content": m["contenido"]} for m in historial[-4:]] + [{"role": "user", "content": mensaje}]
    req = {"model": deps.settings.model_smart, "max_tokens": 200, "system": system, "messages": msgs,
           "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": ROUTE_SCHEMA}}}
    try:
        resp, _ = await deps.chain.call(req, "supervisor", run)
        if resp.stop_reason != "end_turn" or resp.meta.get("cut"):
            return "soporte", "supervisor_sin_respuesta"
        d = json.loads(resp.text)
        if d.get("agente") in ("catalogo", "acceso", "clasificador", "soporte"):
            return d["agente"], d.get("motivo", "")
    except Exception:  # noqa: BLE001
        pass
    return "soporte", "ruteo_fallido"


async def review(deps, run, mensaje: str, respuesta: str, trace: list[dict], perfil: dict, memoria: dict,
                 model: str | None = None) -> tuple[bool, list[str]]:
    """Revisor (Sonnet): (aprobado, motivos). Si no está disponible, no aprueba en silencio: devuelve (True, ['no_disponible'])."""
    system = _system(deps, "revisor", run, perfil, memoria)
    body = json.dumps({"solicitud": mensaje, "respuesta_agente": respuesta, "herramientas_usadas": trace,
                       "tablas_vistas": sorted(run.seen_tables)}, ensure_ascii=False)
    req = {"model": model or deps.settings.model_smart, "max_tokens": 400, "system": system,
           "messages": [{"role": "user", "content": body}],
           "output_config": {"effort": EFFORT["revisor"], "format": {"type": "json_schema", "schema": REVIEW_SCHEMA}}}
    try:
        resp, _ = await deps.chain.call(req, "revisor", run)
        if resp.stop_reason != "end_turn" or resp.meta.get("cut"):
            return True, ["revisor_no_disponible"]
        d = json.loads(resp.text)
        return bool(d["aprobado"]), list(d.get("motivos", []))
    except Exception:  # noqa: BLE001
        return True, ["revisor_no_disponible"]


def parse_classification(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        if d.get("pii") in ("no", "indirecta", "directa") and d.get("fin_sensible") in ("no", "confidencial", "restringido"):
            d["confianza"] = float(d.get("confianza", 0.0))
            d["justificacion"] = str(d.get("justificacion", ""))[:600]
            return {k: d[k] for k in ("pii", "fin_sensible", "confianza", "justificacion")}
    except (ValueError, TypeError):
        pass
    return None
