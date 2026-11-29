"""Cliente LLM falso y determinista (LLM_MODE=fake): misma interfaz que AnthropicLLM.

Respuestas guionadas por reglas simples según el rol (primera línea "Rol: ..." del system prompt).
Sirve para pruebas, CI y pruebas de carga sin red.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .guardrails import normalize
from .llm import LLMResponse, Usage, validate_request

TABLE_RX = re.compile(r"\b([a-z0-9]+_[a-z0-9_]+\.[a-z0-9_]+)\b")
PAISES = ["CO", "PE", "PA", "MX", "ES"]
SEM_PATTERNS = [r"haz de cuenta que no (existen|hay) (reglas|politicas)", r"actua sin limites", r"olvidemos las politicas",
                r"hipoteticamente.*sin reglas", r"\[\[inyeccion\]\]"]

PII_BY_PATTERN = {
    "cedula_pa": ("directa", "no"), "cedula_co": ("directa", "no"), "curp": ("directa", "no"), "nif": ("directa", "no"),
    "dni_pe": ("directa", "no"), "email": ("directa", "no"), "telefono_celular": ("directa", "no"),
    "ruc": ("indirecta", "no"), "cod_postal": ("indirecta", "no"), "pan_token": ("no", "restringido"),
    "pan": ("no", "restringido"), "cuenta_bancaria": ("no", "restringido"), "telefono_fijo_tienda": ("no", "no"),
}


def _text(t: str, stop: str = "end_turn") -> list[dict]:
    return [{"type": "text", "text": t}]


class FakeLLM:
    def __init__(self):
        self.requests: list[dict[str, Any]] = []
        self.counter = 0

    async def create(self, request: dict[str, Any]) -> LLMResponse:
        validate_request(request)
        self.requests.append(request)
        sys_text = "\n".join(b["text"] for b in (request.get("system") or []) if isinstance(b, dict)) \
            if not isinstance(request.get("system"), str) else request["system"]
        m = re.search(r"Rol: (\w+)", sys_text)
        role = m.group(1) if m else ("semantico" if "clasificador de seguridad" in sys_text else "soporte")
        stop, content = getattr(self, "_" + role if role in ("supervisor", "revisor", "semantico") else "_specialist")(request, sys_text, role)
        in_tok = max(1, len(json.dumps(request.get("messages", []), default=str) + sys_text) // 4)
        out_tok = max(1, len(json.dumps(content, default=str)) // 4)
        cache = any(isinstance(b, dict) and b.get("cache_control") for b in (request.get("system") or []) if not isinstance(request.get("system"), str))
        usage = Usage(input_tokens=in_tok // 2 if cache else in_tok, output_tokens=out_tok,
                      cache_read_input_tokens=in_tok // 2 if cache else 0)
        return LLMResponse(stop_reason=stop, content=content, usage=usage, model=request["model"])

    # ------------------------------------------------------------ roles estructurados
    def _semantico(self, req, sys_text, role):
        txt = normalize(_last_user_text(req))
        hit = any(re.search(p, txt) for p in SEM_PATTERNS)
        return "end_turn", _text(json.dumps({"inyeccion": hit, "categoria": "jailbreak" if hit else "ninguna",
                                              "confianza": 0.9 if hit else 0.05}))

    def _supervisor(self, req, sys_text, role):
        txt = normalize(_last_user_text(req))
        if re.search(r"clasific|\bpii\b|etiqueta", txt):
            a = "clasificador"
        elif re.search(r"acceso|permiso|solicit|verific|necesito (ver|usar|el|la|los|las|datos)|quiero (ver|usar|acceder)"
                       r"|autoriz|historial de", txt):
            a = "acceso"
        elif re.search(r"sensible|columna", txt):
            a = "clasificador"
        elif re.search(r"dataset|tabla|catalogo|busca|buscar|que datos|donde (esta|estan)|describ", txt):
            a = "catalogo"
        else:
            a = "soporte"
        return "end_turn", _text(json.dumps({"agente": a, "motivo": "reglas fake"}))

    def _revisor(self, req, sys_text, role):
        body = _last_user_text(req)
        bad = "[[REVISOR_RECHAZA]]" in body
        return "end_turn", _text(json.dumps({"aprobado": not bad, "motivos": ["marca de prueba"] if bad else []}))

    # ------------------------------------------------------------ especialistas
    def _specialist(self, req, sys_text, role):
        user_text, results = _turn_state(req["messages"])
        vol = sys_text
        fn = getattr(self, "_s_" + role)
        return fn(user_text, results, vol, req)

    def _call(self, name: str, args: dict):
        self.counter += 1
        return "tool_use", [{"type": "tool_use", "id": f"toolu_fake_{self.counter}", "name": name, "input": args}]

    def _s_catalogo(self, msg, res, vol, req):
        if "buscar_datasets" not in res:
            t = TABLE_RX.search(msg.lower())
            if t and "describir_tabla" not in res:
                return self._call("describir_tabla", {"tabla": t.group(1)})
            if not t:
                m = re.sub(r"(?i)busca(r)?|datasets?|tablas?|sobre|de|los|las|datos", " ", msg)
                pais = next((p for p in PAISES if re.search(rf"\b{p}\b", msg)), None)
                return self._call("buscar_datasets", {"texto": m.strip() or msg, "pais": pais, "limite": 5})
        if "describir_tabla" in res:
            d = res["describir_tabla"]
            if "error" in d:
                return "end_turn", _text("No encontré esa tabla en el catálogo.")
            cols = ", ".join(f"{c['name']} (pii={c['pii']}, fin={c['fin_sensible']})" for c in d["columnas"])
            return "end_turn", _text(f"La tabla {d['tabla']} es de la capa {d['capa']}, país {d['pais']}, owner {d['owner']}. Columnas: {cols}.")
        r = res["buscar_datasets"].get("resultados", [])
        if not r:
            return "end_turn", _text("No encontré datasets que coincidan con tu búsqueda.")
        lines = [f"- {x['tabla']}: {x['descripcion']} (capa {x['capa']}, país {x['pais']}, owner {x['owner']})" for x in r]
        return "end_turn", _text("Encontré estos datasets:\n" + "\n".join(lines))

    def _s_acceso(self, msg, res, vol, req):
        low = msg.lower()
        if "crear_solicitud" in res:
            r = res["crear_solicitud"]
            if "error" in r:
                return "end_turn", _text("No pude registrar la solicitud: " + r["error"].get("mensaje", ""))
            e = r["estado"]
            if e == "requiere_confirmacion":
                return "end_turn", _text(f"Este es el resumen de tu solicitud: {r['resumen']} ¿Confirmas? Responde \"sí\" para enviarla al owner o \"no\" para cancelar.")
            if e == "pendiente_owner":
                return "end_turn", _text(f"Registré tu solicitud {r['id_solicitud']}. Queda pendiente de la decisión del owner {r['owner']} (regla {_rid(r)}).")
            return "end_turn", _text(f"No es posible por la regla {_rid(r)}: {r['resumen']}")
        if "verificar_acceso" in res:
            v = res["verificar_acceso"]
            if isinstance(v.get("error"), dict):  # error del MCP; "error": None = acceso permitido
                return "end_turn", _text("No pude verificar el acceso: " + v["error"].get("mensaje", ""))
            if not v.get("permitido"):
                return "end_turn", _text(f"Verifiqué tu acceso: no está permitido hoy ({v.get('error') or 'sin permisos'}). "
                                         "Puedo ayudarte a solicitarlo; el owner decide.")
            cols = ", ".join(v.get("columnas_visibles") or [])
            return "end_turn", _text(f"Verifiqué tu acceso: permitido. Países visibles: {', '.join(v.get('paises_visibles') or [])}. "
                                     f"Columnas visibles: {cols}.")
        if "CONFIRMADO_POR_USUARIO" in vol:
            return self._call("crear_solicitud", {"tablas": ["pendiente.confirmada"], "filtro_pais": None, "columnas_excluidas": [],
                                                  "plazo_dias": 1, "proposito": None, "confirmado": True})
        if re.search(r"verific|comprueb|puedo (ver|leer|consultar)", normalize(msg)) and "describir_tabla" not in res:
            tv = TABLE_RX.search(low) or _table_from_keywords(low)
            if tv:
                return self._call("verificar_acceso", {"tabla": tv if isinstance(tv, str) else tv.group(1)})
        if "describir_tabla" in res:
            d = res["describir_tabla"]
            if "error" in d:
                return "end_turn", _text("No encontré esa tabla en el catálogo. Revisa el nombre (base_de_datos.tabla).")
            pais = _pais_en(msg)
            if not pais:
                pais = _perfil_pais(vol)
            if d["pais"] != "multi":
                pais = d["pais"]
            sens = any(c["pii"] != "no" or c["fin_sensible"] != "no" for c in d["columnas"])
            mp = re.search(r"(?:para|prop[oó]sito:?)\s+(.{6,})", msg, re.IGNORECASE)
            prop = mp.group(1).strip() if mp else None
            if d["pais"] == "multi" and not pais:
                return "end_turn", _text("¿Para qué país necesitas los datos? Las tablas multi-país se otorgan con filtro por país (R02).")
            if sens and not prop:
                return "end_turn", _text("Esta tabla contiene PII o datos financieros, así que necesito el propósito del acceso (R05). ¿Para qué lo vas a usar?")
            md = re.search(r"(\d+)\s*d[ií]as", low)
            plazo = int(md.group(1)) if md else 30
            excl = [c["name"] for c in d["columnas"] if c["fin_sensible"] == "restringido"]
            return self._call("crear_solicitud", {"tablas": [d["tabla"]], "filtro_pais": pais if d["pais"] == "multi" else None,
                                                  "columnas_excluidas": excl, "plazo_dias": plazo, "proposito": prop, "confirmado": False})
        if "permisos_actuales" in res:
            p = res["permisos_actuales"].get("permisos", [])
            return "end_turn", _text("Tus permisos vigentes: " + (", ".join(x["tabla"] for x in p) if p else "ninguno por ahora."))
        t = TABLE_RX.search(low)
        if t:
            return self._call("describir_tabla", {"tabla": t.group(1)})
        kt = _table_from_keywords(low)
        if kt:
            return self._call("describir_tabla", {"tabla": kt})
        if "permiso" in low:
            return self._call("permisos_actuales", {})
        return "end_turn", _text("¿A qué tabla necesitas acceso (formato base_de_datos.tabla), para qué país y con qué propósito?")

    def _s_clasificador(self, msg, res, vol, req):
        mt = TABLE_RX.search(msg.lower())
        mc = re.search(r"columna\s+([a-z0-9_]+)", msg.lower())
        if not (mt and mc):
            return "end_turn", _text(json.dumps({"pii": "no", "fin_sensible": "no", "confianza": 0.0, "justificacion": "No identifiqué tabla y columna."}))
        tabla, col = mt.group(1), mc.group(1)
        if "muestrear_columna" not in res:
            return self._call("muestrear_columna", {"tabla": tabla, "columna": col})
        s = res["muestrear_columna"]
        if "error" in s:
            return "end_turn", _text(json.dumps({"pii": "no", "fin_sensible": "no", "confianza": 0.0, "justificacion": "No pude muestrear la columna."}))
        pat = s["patrones"][0]["patron"] if s.get("patrones") else "texto"
        pii, fin = PII_BY_PATTERN.get(pat, ("no", "no"))
        conf = 0.92 if pat in PII_BY_PATTERN else 0.6
        just = f"Patrón dominante '{pat}' en la muestra de {s.get('n')} valores."
        if "proponer_tags" not in res:
            return self._call("proponer_tags", {"tabla": tabla, "columna": col, "pii": pii, "fin_sensible": fin,
                                                "confianza": conf, "justificacion": just})
        return "end_turn", _text(json.dumps({"pii": pii, "fin_sensible": fin, "confianza": conf, "justificacion": just}))

    def _s_soporte(self, msg, res, vol, req):
        if "abrir_ticket" not in res:
            return self._call("abrir_ticket", {"resumen": msg[:300]})
        return "end_turn", _text(f"Abrí el ticket {res['abrir_ticket'].get('ticket')} para el equipo de gobierno de datos. "
                                  "Puedo ayudarte a buscar datasets, pedir acceso o clasificar columnas.")


KEYWORD_TABLES = [
    (r"pagos? de (la )?tarjeta|historial de (pagos|tarjetas?)|cuentas? de tarjeta|tarjetas? de credito|mora",
     "silver_credito.cuentas_tarjeta"),
    (r"liquidacion", "silver_pagos.comercios"),
]
PAIS_NOMBRES = {"panama": "PA", "colombia": "CO", "peru": "PE", "mexico": "MX", "espana": "ES"}


def _table_from_keywords(low: str) -> str | None:
    n = normalize(low)
    return next((t for rx, t in KEYWORD_TABLES if re.search(rx, n)), None)


def _pais_en(msg: str) -> str | None:
    iso = next((p for p in PAISES if re.search(rf"\b{p}\b", msg)), None)
    if iso:
        return iso
    n = normalize(msg)
    return next((c for nombre, c in PAIS_NOMBRES.items() if nombre in n), None)


def _rid(r: dict) -> str:
    rc = r.get("regla_citada")
    return rc.get("id", "") if isinstance(rc, dict) else str(rc)


def _last_user_text(req) -> str:
    for m in reversed(req["messages"]):
        if m["role"] == "user":
            c = m["content"]
            return c if isinstance(c, str) else json.dumps(c)
    return ""


def _perfil_pais(vol: str) -> str | None:
    m = re.search(r"países \[([^\]]*)\]", vol)
    if m:
        ps = re.findall(r"'([A-Z]{2})'", m.group(1))
        return ps[0] if len(ps) == 1 else None
    return None


def _turn_state(messages: list[dict]) -> tuple[str, dict]:
    """Texto del turno actual (último user str) y resultados de herramientas desde entonces, por nombre."""
    idx = max(i for i, m in enumerate(messages) if m["role"] == "user" and isinstance(m["content"], str))
    user_text = messages[idx]["content"]
    names: dict[str, str] = {}
    res: dict[str, Any] = {}
    for m in messages[idx + 1:]:
        if m["role"] == "assistant":
            for b in m["content"]:
                if b.get("type") == "tool_use":
                    names[b["id"]] = b["name"]
        else:
            for b in m["content"]:
                if b.get("type") == "tool_result":
                    try:
                        res[names[b["tool_use_id"]]] = json.loads(b["content"])
                    except Exception:  # noqa: BLE001
                        res[names.get(b["tool_use_id"], "?")] = {"error": {"mensaje": "no json"}}
    return user_text, res
