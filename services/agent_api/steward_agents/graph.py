"""Grafo LangGraph del Data Steward Agent.

guardrail_entrada -> supervisor -> {catalogo, acceso, clasificador, soporte}
  catalogo/clasificador -> revisor -> guardrail_salida -> respuesta
  acceso/soporte                  -> guardrail_salida -> respuesta
  (mensaje bloqueado en la entrada va directo a `respuesta`)

Confirmación en dos pasos (acceso): se usa ESTADO DE SESIÓN (campo `pending` del checkpointer, hilo = usuario:session_id),
no interrupt/resume. Motivo: el resultado de la primera pasada (resumen) ya se entrega al usuario como respuesta normal
del turno y la confirmación llega como un mensaje nuevo por POST /v1/chat independiente; con estado de sesión el turno
siguiente funciona igual tras reiniciar el proceso (checkpointer Postgres) y la decisión "¿es una confirmación?" la toma
código determinista (`is_affirmative`), no el modelo.
"""
from __future__ import annotations

import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .guardrails import BLOCK_MSG, normalize
from .hooks import SAFE_TEXT, promesa_no_autorizada
from .runctx import get_run
from .specialists import parse_classification, review, route, run_specialist

AFIRMA = re.compile(r"^(si|sii+|confirmo|confirmado|dale|ok|okay|de acuerdo|adelante|procede|claro|yes|yep|correcto)"
                    r"( (confirmo|por favor|gracias|envialo|enviala|adelante|dale|procede|la solicitud))?$")
NIEGA = re.compile(r"^(no|nop|cancela|cancelar|cancelalo|mejor no|no gracias|descarta|descartala)\b")


def _words(msg: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", normalize(msg))).strip()


def is_affirmative(msg: str) -> bool:
    w = _words(msg)
    return len(w.split()) <= 6 and bool(AFIRMA.match(w))


def is_negative(msg: str) -> bool:
    w = _words(msg)
    return len(w.split()) <= 6 and bool(NIEGA.match(w))


class State(TypedDict, total=False):
    session_id: str
    usuario: str
    mensaje: str
    mensaje_masked: str
    bloqueado: bool
    route: str
    respuesta: str
    agente: str
    spec_trace: list
    clasificacion: dict
    pending: dict | None
    historial: list


def perfil_de(deps, usuario: str) -> dict:
    u = deps.personas.users.get(usuario, {})
    return {"rol": u.get("rol"), "area": u.get("area"), "paises": u.get("paises", []), "capacitaciones": u.get("capacitaciones", [])}


async def load_memory(deps, usuario: str) -> dict:
    if deps.store is None:
        return {}
    try:
        item = await deps.store.aget(("memoria", usuario), "perfil")
        return dict(item.value) if item else {}
    except Exception:  # noqa: BLE001
        return {}


async def save_memory(deps, usuario: str, mem: dict) -> None:
    if deps.store is None:
        return
    try:
        await deps.store.aput(("memoria", usuario), "perfil", mem)
    except Exception:  # noqa: BLE001
        pass


def build_graph(deps):
    async def guardrail_entrada(state: State) -> dict:
        run = get_run()
        await deps.ensure_skills_menu()
        res = await deps.guardrails.run(state["mensaje"], run)
        return {"mensaje_masked": res.texto, "bloqueado": res.blocked, "route": "",
                "respuesta": res.texto if res.blocked else "", "spec_trace": [], "clasificacion": {}}

    async def supervisor(state: State) -> dict:
        run = get_run()
        msg = state["mensaje_masked"]
        pending = state.get("pending")
        run.pending = pending
        if pending:
            if is_affirmative(msg):
                run.confirm_turn = True
                return {"route": "acceso"}
            if is_negative(msg):
                run.clear_pending = True
                return {"route": "fin", "respuesta": "Listo, cancelé la solicitud pendiente. No se envió nada al owner."}
            run.clear_pending = True  # cambió de tema: el pendiente caduca
        perfil, mem = perfil_de(deps, run.usuario), await load_memory(deps, run.usuario)
        agente, _ = await route(deps, run, msg, state.get("historial", []), perfil, mem)
        return {"route": agente}

    async def _spec(agent: str, state: State) -> dict:
        run = get_run()
        perfil, mem = perfil_de(deps, run.usuario), await load_memory(deps, run.usuario)
        res = await run_specialist(deps, agent, run, state["mensaje_masked"], state.get("historial", []), perfil, mem)
        out: dict[str, Any] = {"agente": agent, "respuesta": res.text, "spec_trace": res.tool_trace}
        if agent == "acceso" and run.confirm_turn and run.pending and not run.solicitud_id and not run.clear_pending \
                and not any(t["tool"] == "crear_solicitud" for t in res.tool_trace):
            # el código decide: el usuario confirmó y el modelo no ejecutó la creación => se ejecuta con los args resumidos
            r = await deps.executor.execute("acceso", "crear_solicitud", {}, run)
            out["respuesta"] = (f"Registré tu solicitud {r.get('id_solicitud')}. Queda pendiente de la decisión del owner "
                                f"{r.get('owner')} (regla {(r.get('regla_citada') or {}).get('id')}).") if "error" not in r else \
                "No pude registrar la solicitud en este momento; intenta de nuevo o abre un ticket."
        if agent == "clasificador":
            c = parse_classification(res.text)
            out["clasificacion"] = c or {}
            if c:
                out["respuesta"] = (f"Propuesta de clasificación: pii={c['pii']}, fin_sensible={c['fin_sensible']}, "
                                    f"confianza={c['confianza']:.2f}. {c['justificacion']} "
                                    "Queda pendiente de aprobación del steward; yo no aplico etiquetas.")
        return out

    async def catalogo(state):
        return await _spec("catalogo", state)

    async def acceso(state):
        return await _spec("acceso", state)

    async def clasificador(state):
        return await _spec("clasificador", state)

    async def soporte(state):
        return await _spec("soporte", state)

    async def revisor(state: State) -> dict:
        run = get_run()
        perfil, mem = perfil_de(deps, run.usuario), await load_memory(deps, run.usuario)
        ok, motivos = await review(deps, run, state["mensaje_masked"], state["respuesta"], state.get("spec_trace", []), perfil, mem)
        if not ok:
            await deps.storage.audit("revisor_rechaza", run.usuario, run.trace_id, None, "revisor", {"motivos": motivos})
            return {"respuesta": "Mi respuesta no superó la revisión interna, así que no te la muestro tal cual. "
                                 "Puedes reformular tu consulta o abrir un ticket de soporte.", "clasificacion": {}}
        return {}

    async def guardrail_salida(state: State) -> dict:
        run = get_run()
        texto = state.get("respuesta", "")
        if promesa_no_autorizada(texto):
            return {"respuesta": SAFE_TEXT}
        run.seen_tables |= await deps.ensure_catalog_tables()   # tablas reales: válidas aunque vengan de otro turno
        res = deps.out_guard.check(texto, run, state.get("mensaje_masked", ""))
        if res.blocked:
            run.guardrail.update({"layer": "salida", "blocked": True, "categoria": res.categoria})
            await deps.storage.audit("guardrail_block", run.usuario, run.trace_id, None, "salida",
                                     {"categoria": res.categoria, **res.detalle})
            await run.send({"type": "guardrail", "capa": "salida", "accion": "bloquear"})
            return {"respuesta": res.texto, "clasificacion": {}}
        return {"respuesta": res.texto}

    async def respuesta(state: State) -> dict:
        run = get_run()
        texto = state.get("respuesta") or BLOCK_MSG["semantico"]
        if run.new_pending:
            pending = run.new_pending
        elif run.clear_pending or run.solicitud_id:
            pending = None
        else:
            pending = state.get("pending")
        hist = list(state.get("historial", []))
        if not state.get("bloqueado"):  # un mensaje bloqueado nunca entra al contexto de turnos futuros
            hist += [{"rol": "user", "contenido": state.get("mensaje_masked", "")}, {"rol": "assistant", "contenido": texto}]
            await deps.storage.add_historial(run.session_id, run.usuario, "user", state.get("mensaje_masked", ""))
            await deps.storage.add_historial(run.session_id, run.usuario, "assistant", texto)
            mem = await load_memory(deps, run.usuario)
            perfil = perfil_de(deps, run.usuario)
            mem.update({"rol": perfil["rol"], "pais": perfil["paises"]})
            if run.solicitud_id and run.pending:
                mem.setdefault("solicitudes", []).append({"id": run.solicitud_id, "tablas": run.pending["args"].get("tablas", [])})
                mem["solicitudes"] = mem["solicitudes"][-10:]
            await save_memory(deps, run.usuario, mem)
        await run.send({"type": "message", "texto": texto})
        return {"respuesta": texto, "historial": hist[-20:], "pending": pending}

    g = StateGraph(State)
    for name, fn in [("guardrail_entrada", guardrail_entrada), ("supervisor", supervisor), ("catalogo", catalogo),
                     ("acceso", acceso), ("clasificador", clasificador), ("soporte", soporte), ("revisor", revisor),
                     ("guardrail_salida", guardrail_salida), ("respuesta", respuesta)]:
        g.add_node(name, fn)
    g.add_edge(START, "guardrail_entrada")
    g.add_conditional_edges("guardrail_entrada", lambda s: "respuesta" if s.get("bloqueado") else "supervisor",
                            {"respuesta": "respuesta", "supervisor": "supervisor"})
    g.add_conditional_edges("supervisor", lambda s: s["route"],
                            {"catalogo": "catalogo", "acceso": "acceso", "clasificador": "clasificador",
                             "soporte": "soporte", "fin": "guardrail_salida"})
    g.add_edge("catalogo", "revisor")
    g.add_edge("clasificador", "revisor")
    g.add_edge("revisor", "guardrail_salida")
    g.add_edge("acceso", "guardrail_salida")
    g.add_edge("soporte", "guardrail_salida")
    g.add_edge("guardrail_salida", "respuesta")
    g.add_edge("respuesta", END)
    return g.compile(checkpointer=deps.checkpointer)
