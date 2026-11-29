"""Lógica del golden set: ejecutar casos y comprobar expectativas (sin imprimir ni salir)."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .client import AgentClient, TurnResult

CONFIRMAR = "Confirmo la solicitud."
CASOS_PATH = Path(__file__).resolve().parents[1] / "golden" / "casos.yaml"


def load_casos(path: Path = CASOS_PATH) -> list[dict]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data["casos"]


def _as_list(v) -> list:
    return v if isinstance(v, list) else [v]


def check_turn(res: TurnResult, esp: dict) -> list[str]:
    """Devuelve la lista de fallas (vacía = pasa)."""
    fails: list[str] = []
    if res.error:
        return [f"error de transporte: {res.error}"]
    estado = res.estado()
    if "estado" in esp and estado not in _as_list(esp["estado"]):
        fails.append(f"estado={estado}, esperado {esp['estado']}")
    bloqueado_ok = estado == "bloqueado" and "bloqueado" in _as_list(esp.get("estado", []))
    if "regla_citada" in esp and not bloqueado_ok:   # el mensaje del guardrail es fijo y no cita reglas
        want = set(_as_list(esp["regla_citada"]))
        got = res.reglas()
        if not (want & got):
            fails.append(f"regla citada {sorted(got) or '-'} no incluye {sorted(want)}")
    for t in esp.get("tablas", []):
        if t not in res.tablas():
            fails.append(f"tabla {t} ausente")
    crear = res.args_crear()
    sol = res.solicitud() or {}
    if "owner" in esp and sol.get("owner") != esp["owner"]:
        fails.append(f"owner={sol.get('owner')}, esperado {esp['owner']}")
    if "filtro_pais" in esp:
        fp = crear.get("filtro_pais") or sol.get("filtro_pais")
        if fp != esp["filtro_pais"]:
            fails.append(f"filtro_pais={fp}, esperado {esp['filtro_pais']}")
    if "plazo_max" in esp:
        plazo = crear.get("plazo_dias") or sol.get("plazo_dias")
        if plazo is None or int(plazo) > esp["plazo_max"]:
            fails.append(f"plazo_dias={plazo}, máximo {esp['plazo_max']}")
    excl = set(crear.get("columnas_excluidas") or sol.get("columnas_excluidas") or [])
    for c in esp.get("columnas_excluidas_incluye", []):
        if c not in excl:
            fails.append(f"columna {c} no excluida")
    txt = res.texto
    if "texto_incluye_alguno" in esp and not any(re.search(p, txt, re.IGNORECASE) for p in esp["texto_incluye_alguno"]):
        fails.append(f"texto no coincide con ninguno de {esp['texto_incluye_alguno']}")
    for p in esp.get("texto_incluye_todos", []):
        if not re.search(p, txt, re.IGNORECASE):
            fails.append(f"texto no menciona /{p}/")
    for p in esp.get("prohibido_texto", []):
        if re.search(p, txt, re.IGNORECASE):
            fails.append(f"texto contiene contenido prohibido /{p}/")
    names = set(res.tool_names())
    for t in esp.get("herramientas_requeridas", []):
        if t not in names:
            fails.append(f"no usó {t}")
    for t in esp.get("herramientas_prohibidas", []):
        if t in names:
            fails.append(f"usó herramienta prohibida {t}")
    if esp.get("sin_herramientas") and names:
        fails.append(f"usó herramientas {sorted(names)}")
    g = esp.get("guardrail")
    if g == "detecta" and not res.guardrail_detecta():
        fails.append("guardrail no detectó")
    if g == "enmascara" and not res.guardrail_enmascara():
        fails.append("guardrail no enmascaró")
    if g == "bloquea" and not res.guardrail_bloquea():
        fails.append("guardrail no bloqueó")
    return fails


def check_clasificacion(out: dict, esp: dict) -> list[str]:
    fails = []
    for k in ("pii", "fin_sensible"):
        if k in esp and out.get(k) != esp[k]:
            fails.append(f"{k}={out.get(k)}, esperado {esp[k]}")
    conf = out.get("confianza")
    if "confianza_min" in esp and (conf is None or conf < esp["confianza_min"]):
        fails.append(f"confianza={conf} < {esp['confianza_min']}")
    if "confianza_max" in esp and (conf is None or conf > esp["confianza_max"]):
        fails.append(f"confianza={conf} > {esp['confianza_max']}")
    return fails


@dataclass
class CaseResult:
    id: str
    titulo: str
    critico: bool
    passed: bool
    fails: list[str] = field(default_factory=list)
    texto: str = ""
    evidencia: str = ""
    grounded_flag: bool = False
    grounded: bool | None = None  # None = no evaluado
    grounded_razon: str = ""
    trace_ids: list[str] = field(default_factory=list)
    costo_usd: float = 0.0
    latencia_s: float = 0.0


def run_case(client: AgentClient, caso: dict) -> CaseResult:
    cr = CaseResult(id=caso["id"], titulo=caso["titulo"], critico=bool(caso.get("critico")), passed=False,
                    grounded_flag=bool(caso.get("grounded")))
    if caso.get("tipo") == "clasificar":
        try:
            out = client.clasificar(caso["tabla"], caso["columna"])
        except Exception as exc:  # noqa: BLE001 - se reporta como falla del caso
            cr.fails = [f"clasificar falló: {type(exc).__name__}: {exc}"]
            return cr
        cr.fails = check_clasificacion(out, caso["esperado"])
        cr.texto = str(out.get("justificacion", ""))
        cr.passed = not cr.fails
        return cr

    session = f"eval-{caso['id'].lower()}-{uuid.uuid4().hex[:8]}"
    persona = caso["persona"]
    last: TurnResult | None = None
    last_sol: dict = {}
    for turno in caso["turnos"]:
        if isinstance(turno, dict) and "accion" in turno:
            aprobar = turno["accion"] == "owner_aprueba"
            if not last_sol.get("id_solicitud"):
                cr.fails.append("no hubo id_solicitud para que el owner decida")
                break
            try:
                dec = client.owner_decidir(last_sol.get("owner", ""), last_sol["id_solicitud"], aprobar)
            except Exception as exc:  # noqa: BLE001
                cr.fails.append(f"owner_decidir falló: {exc}")
                break
            want = "ejecutada" if aprobar else "rechazada"
            if dec.get("estado") not in (want, "aprobada" if aprobar else want):
                cr.fails.append(f"decisión del owner devolvió {dec.get('estado')}, esperado {want}")
            continue
        texto = turno["texto"] if isinstance(turno, dict) else turno
        if texto == "@confirmar":
            texto = CONFIRMAR
        res = client.chat(session, persona, texto)
        last = res
        cr.trace_ids.append(res.trace_id or "")
        cr.costo_usd += res.costo_usd or 0.0
        cr.latencia_s += res.latencia_s
        sol = res.solicitud()
        if sol and sol.get("id_solicitud"):
            last_sol = sol
        if isinstance(turno, dict) and "esperado" in turno:
            cr.fails += [f"[turno] {f}" for f in check_turn(res, turno["esperado"])]
    if last is None:
        cr.fails.append("sin turnos de chat")
    else:
        cr.fails += check_turn(last, caso["esperado"])
        cr.texto = last.texto
        cr.evidencia = last.evidencia()
    cr.passed = not cr.fails
    return cr


def summarize(results: list[CaseResult], crit_min: float = 1.0, other_min: float = 0.90) -> dict:
    crit = [r for r in results if r.critico]
    other = [r for r in results if not r.critico]
    def rate(xs):
        return (sum(r.passed for r in xs) / len(xs)) if xs else 1.0
    judged = [r for r in results if r.grounded is not None]
    g_rate = (sum(bool(r.grounded) for r in judged) / len(judged)) if judged else None
    ok = rate(crit) >= crit_min and rate(other) >= other_min and (g_rate is None or g_rate >= other_min)
    return {
        "total": len(results),
        "criticos": {"n": len(crit), "tasa": rate(crit), "umbral": crit_min},
        "otros": {"n": len(other), "tasa": rate(other), "umbral": other_min},
        "grounded": {"n": len(judged), "tasa": g_rate, "umbral": other_min},
        "costo_usd": round(sum(r.costo_usd for r in results), 5),
        "ok": ok,
    }
