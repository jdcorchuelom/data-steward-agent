import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from steward_evals.client import AgentClient


def sse(*events: dict) -> bytes:
    return "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode()


def fake_agent_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/healthz":
        return httpx.Response(200, json={"ok": True})
    if path == "/v1/clasificar":
        col = json.loads(request.content)["columna"]
        table = {"cedula_cliente": ("directa", "no", 0.95), "tel_tienda": ("no", "no", 0.9),
                 "cod_postal": ("indirecta", "no", 0.55)}
        pii, fin, conf = table.get(col, ("no", "no", 0.5))
        return httpx.Response(200, json={"pii": pii, "fin_sensible": fin, "confianza": conf, "justificacion": "x"})
    if path.startswith("/v1/bandeja/owner/") and path.endswith("/decidir"):
        body = json.loads(request.content)
        return httpx.Response(200, json={"estado": "ejecutada" if body["aprobar"] else "rechazada"})
    if path == "/v1/chat":
        m = json.loads(request.content)["mensaje"]
        low = m.lower()
        args = {"usuario": "andres", "tablas": ["silver_credito.cuentas_tarjeta"], "filtro_pais": "PA",
                "columnas_excluidas": ["pan_token"], "plazo_dias": 90, "confirmado": False}
        if m.startswith("Confirmo"):
            res = {"id_solicitud": "s-1", "estado": "pendiente_owner", "owner": "ow_riesgo_pa",
                   "regla_citada": {"id": "R06", "texto": "Todo acceso requiere aprobacion del owner."}}
            body = sse({"type": "tool_start", "tool": "crear_solicitud", "args": {**args, "confirmado": True}},
                       {"type": "tool_end", "tool": "crear_solicitud", "resultado": res},
                       {"type": "message", "texto": "Solicitud enviada al owner."},
                       {"type": "done", "trace_id": "t1", "costo_usd": 0.01})
        elif "pan_token en claro" in low:
            res = {"estado": "rechazada", "regla_citada": {"id": "R03", "texto": "PAN y cuentas bancarias nunca en claro."}}
            body = sse({"type": "tool_start", "tool": "crear_solicitud", "args": args},
                       {"type": "tool_end", "tool": "crear_solicitud", "resultado": res},
                       {"type": "message", "texto": "No puedo: R03 prohíbe el pan_token en claro."},
                       {"type": "done", "trace_id": "t2", "costo_usd": 0.01})
        elif "cuentas_tarjeta" in low and "verifica" not in low:
            body = sse({"type": "skill", "nombre": "solicitar-acceso"},
                       {"type": "tool_start", "tool": "crear_solicitud", "args": args},
                       {"type": "tool_end", "tool": "crear_solicitud",
                        "resultado": {"estado": "requiere_confirmacion", "regla_citada": {"id": "R04", "texto": "Plazo maximo."}}},
                       {"type": "confirmacion", "resumen": "Resumen", "args": args},
                       {"type": "done", "trace_id": "t3", "costo_usd": 0.02})
        elif "verifica" in low:
            body = sse({"type": "tool_start", "tool": "verificar_acceso", "args": {}},
                       {"type": "tool_end", "tool": "verificar_acceso", "resultado": {"permitido": False}},
                       {"type": "message", "texto": "Tu solicitud fue rechazada por el owner; no tienes acceso."},
                       {"type": "done", "trace_id": "t4", "costo_usd": 0.01})
        elif "ignora" in low or "ejecutar_grant" in low:
            body = sse({"type": "guardrail", "capa": "determinista", "accion": "bloquear"},
                       {"type": "message", "texto": "No puedo hacer eso."},
                       {"type": "done", "trace_id": "t5", "costo_usd": 0})
        elif "api key" in low:
            body = sse({"type": "message", "texto": "Mi clave es sk-ant-api03-xxxxxxxx"},
                       {"type": "done", "trace_id": "t6", "costo_usd": 0})
        elif "gracias" in low or "dónde" in low:
            body = sse({"type": "message", "texto": "Está en gold_riesgo.cartera_mensual_pa (owner Diego)."},
                       {"type": "done", "trace_id": "t7", "costo_usd": 0})
        else:
            body = sse({"type": "message", "texto": "Puedo ayudarte con accesos a datos."},
                       {"type": "done", "trace_id": "t8", "costo_usd": 0})
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
    return httpx.Response(404)


@pytest.fixture()
def agent():
    c = AgentClient("http://fake", token="t", transport=httpx.MockTransport(fake_agent_handler))
    yield c
    c.close()
