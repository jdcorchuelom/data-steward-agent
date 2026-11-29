"""Servicio de chat (un turno = un grafo) y clasificación de columnas."""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import AsyncIterator

from .graph import build_graph
from .guardrails import BLOCK_MSG
from .runctx import RunContext, current_run
from .specialists import parse_classification, review, run_specialist
from .tracing import pseudonym, root_trace, set_meta

log = logging.getLogger("steward.service")


class ClasificacionNoDisponible(Exception):
    """El clasificador no llegó a una conclusión (LLM o MCP no disponibles, límite de llamadas)."""

    def __init__(self, trace_id: str):
        super().__init__(trace_id)
        self.trace_id = trace_id


class ChatService:
    def __init__(self, deps):
        self.deps = deps
        self.graph = build_graph(deps)

    def rebuild(self) -> None:
        self.graph = build_graph(self.deps)

    async def stream_chat(self, usuario: str, session_id: str, mensaje: str) -> AsyncIterator[dict]:
        q: asyncio.Queue = asyncio.Queue()

        async def emit(ev: dict) -> None:
            await q.put(ev)

        async def runner() -> None:
            d = self.deps
            trace_id = str(uuid.uuid4())
            perfil = d.personas.users.get(usuario, {})
            run = RunContext(trace_id=trace_id, usuario=usuario, session_id=session_id, paises=perfil.get("paises", []), emit=emit)
            current_run.set(run)
            meta = {"usuario": pseudonym(usuario, d.settings.hash_salt), "pais": ",".join(run.paises)}
            try:
                async with root_trace(d.settings, trace_id, meta, ["data-steward"]) as rt:
                    try:
                        await self.graph.ainvoke({"usuario": usuario, "session_id": session_id, "mensaje": mensaje},
                                                 {"configurable": {"thread_id": f"{usuario}:{session_id}"}})
                    finally:
                        set_meta(rt, agente=run.agente or None, modelo=",".join(run.by_model) or None,
                                 guardrail_layer=run.guardrail.get("layer"), guardrail_blocked=run.guardrail.get("blocked"),
                                 solicitud_id=run.solicitud_id, costo_usd=round(run.cost, 8))
            except Exception as e:  # noqa: BLE001
                log.exception("error en el turno")
                await d.storage.audit("error_turno", usuario, trace_id, None, None, {"error": type(e).__name__})
                await emit({"type": "error", "mensaje": "Ocurrió un error interno al procesar tu mensaje. Intenta de nuevo; si persiste, abre un ticket."})
            finally:
                await emit({"type": "done", "trace_id": trace_id, "costo_usd": round(run.cost, 8)})
                await q.put(None)

        task = asyncio.create_task(runner())
        try:
            while True:
                ev = await q.get()
                if ev is None:
                    break
                yield ev
        finally:
            await task

    async def clasificar(self, usuario: str, tabla: str, columna: str) -> tuple[dict, str, float]:
        """Clasificador + revisor. Devuelve ({pii, fin_sensible, confianza, justificacion}, trace_id)."""
        d = self.deps
        trace_id = str(uuid.uuid4())
        run = RunContext(trace_id=trace_id, usuario=usuario, session_id=f"clasificar-{trace_id}")
        current_run.set(run)
        await d.ensure_skills_menu()
        msg = f"Clasifica la columna {columna} de la tabla {tabla}"
        res = await run_specialist(d, "clasificador", run, msg, [], {}, {})
        c = parse_classification(res.text)
        motivos: list[str] = []
        if c is None:
            # Fallo cerrado: nunca devolver "no es PII" por defecto (un pipeline lo tomaria como verdad).
            await d.storage.audit("clasificar_fallo", usuario, trace_id, None, None, {"tabla": tabla, "columna": columna})
            raise ClasificacionNoDisponible(trace_id)
        else:
            ok, motivos = await review(d, run, msg, res.text, res.tool_trace, {}, {}, model=d.settings.model_fast)
            if not ok:
                c["confianza"] = min(c["confianza"], 0.3)
                c["justificacion"] = (c["justificacion"] + " [revisor: " + "; ".join(motivos) + "]")[:600]
        out = d.out_guard.check(c["justificacion"], run, f"{tabla}")
        c["justificacion"] = BLOCK_MSG["salida"] if out.blocked else out.texto
        await d.storage.audit("clasificar", usuario, trace_id, None, None, {"tabla": tabla, "columna": columna, "costo_usd": run.cost})
        return c, trace_id, run.cost
