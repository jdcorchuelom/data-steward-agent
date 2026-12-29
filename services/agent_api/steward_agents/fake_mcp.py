"""MCP falso en proceso: implementa los nombres y salidas de CONTRACTS §4 para pruebas y LLM_MODE=fake.

No importa nada de services/mcp_server. La política aquí es mínima (R01, R02) y solo sirve para ejercitar
el flujo del agente; la política real vive en el servidor MCP.
"""
from __future__ import annotations

import copy
import itertools
from pathlib import Path
from typing import Any


def _c(name, typ, desc, pii="no", fin="no"):
    return {"name": name, "type": typ, "descripcion": desc, "pii": pii, "fin_sensible": fin}


DEFAULT_CATALOG: dict[str, dict] = {
    "silver_clientes.clientes": {"capa": "silver", "dominio": "clientes", "pais": "multi", "owner": "ow_clientes",
                                 "descripcion": "Clientes de todas las sedes", "columnas": [
        _c("id_cliente", "string", "Identificador interno"), _c("pais_iso", "string", "País (CO, PE, PA, MX, ES)"),
        _c("cedula_cliente", "string", "Documento de identidad", "directa"), _c("curp", "string", "CURP (México)", "directa"),
        _c("nif", "string", "NIF (España)", "directa"), _c("cod_postal", "string", "Código postal", "indirecta"),
        _c("observaciones", "string", "Texto libre del agente de servicio", "directa")]},
    "silver_credito.cuentas_tarjeta": {"capa": "silver", "dominio": "credito", "pais": "PA", "owner": "ow_riesgo_pa",
                                       "descripcion": "Cuentas de tarjeta propia", "columnas": [
        _c("id_cuenta", "string", "Cuenta"), _c("pan_token", "string", "Token del PAN", "no", "restringido"),
        _c("limite", "decimal", "Límite de crédito", "no", "confidencial"), _c("cedula_cliente", "string", "Documento", "directa")]},
    "silver_pagos.liquidaciones": {"capa": "silver", "dominio": "pagos", "pais": "multi", "owner": "ow_pagos",
                                   "descripcion": "Liquidaciones a comercios", "columnas": [
        _c("id_liquidacion", "string", "Liquidación"), _c("pais_iso", "string", "País"),
        _c("ruc_comercio", "string", "RUC del comercio", "indirecta"),
        _c("cuenta_liquidacion", "string", "Cuenta bancaria de liquidación", "no", "restringido"),
        _c("monto", "decimal", "Monto", "no", "confidencial")]},
    "silver_tiendas.tiendas": {"capa": "silver", "dominio": "tiendas", "pais": "multi", "owner": "ow_ventas_pe",
                               "descripcion": "Tiendas físicas", "columnas": [
        _c("id_tienda", "string", "Tienda"), _c("pais_iso", "string", "País"),
        _c("tel_tienda", "string", "Teléfono de la tienda (línea fija comercial, no es PII)")]},
    "gold_ventas.ventas_diarias": {"capa": "gold", "dominio": "ventas", "pais": "PE", "owner": "ow_ventas_pe",
                                   "descripcion": "Ventas diarias agregadas por tienda", "columnas": [
        _c("fecha", "date", "Fecha"), _c("id_tienda", "string", "Tienda"), _c("monto_total", "decimal", "Monto agregado")]},
    "bronze_pagos.raw_tx": {"capa": "bronze", "dominio": "pagos", "pais": "multi", "owner": "ow_pagos",
                            "descripcion": "Transacciones crudas", "columnas": [_c("payload", "string", "JSON crudo", "directa", "restringido")]},
}

PATTERN_BY_COLUMN = {"cedula_cliente": ("cedula_pa", 48), "curp": ("curp", 50), "nif": ("nif", 50),
                     "cod_postal": ("cod_postal", 50), "observaciones": ("email", 20), "pan_token": ("pan_token", 50),
                     "cuenta_liquidacion": ("cuenta_bancaria", 50), "tel_tienda": ("telefono_fijo_tienda", 50),
                     "ruc_comercio": ("ruc", 50)}


REGLAS = {"R01": "La capa bronze nunca se otorga a consumidores.",
          "R02": "Toda tabla multi-país exige filtro por país.",
          "R06": "Todo acceso requiere aprobación del owner."}


def _regla(rid: str) -> dict:
    return {"id": rid, "texto": REGLAS[rid]}


class FakeMCP:
    def __init__(self, catalog: dict | None = None, skills_dir: Path | None = None):
        self.catalog = copy.deepcopy(catalog or DEFAULT_CATALOG)
        self.skills_dir = Path(skills_dir) if skills_dir else None
        self.calls: list[tuple[str, dict]] = []
        self.solicitudes: dict[str, dict] = {}
        self.propuestas: dict[str, dict] = {}
        self.permisos: dict[str, list] = {}
        self._ids = itertools.count(1)

    def set_description(self, tabla: str, texto: str) -> None:
        self.catalog[tabla]["descripcion"] = texto

    async def read_resource(self, uri: str) -> str:
        name = uri.removeprefix("skill://")
        if self.skills_dir and self.skills_dir.exists():
            if name == "index":
                lines = []
                for p in sorted(self.skills_dir.glob("*/SKILL.md")):
                    meta = _front(p.read_text(encoding="utf-8"))
                    lines.append(f"- {meta.get('name', p.parent.name)}: {meta.get('description', '')}")
                return "\n".join(lines)
            p = self.skills_dir / name / "SKILL.md"
            if p.exists():
                return p.read_text(encoding="utf-8")
        raise FileNotFoundError(uri)

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, copy.deepcopy(args)))
        fn = getattr(self, "t_" + name, None)
        if not fn:
            return {"error": {"code": "tool_desconocida", "mensaje": name}}
        return fn(**args)

    # --- herramientas §4
    def t_buscar_datasets(self, texto: str, pais: str | None = None, limite: int = 5):
        words = [w for w in texto.lower().split() if len(w) > 2]
        out = []
        for t, m in self.catalog.items():
            hay = (t + " " + m["descripcion"] + " " + m["dominio"]).lower()
            score = sum(w in hay for w in words)
            if score and (not pais or m["pais"] in (pais, "multi")):
                out.append({"tabla": t, "descripcion": m["descripcion"], "capa": m["capa"], "dominio": m["dominio"],
                            "pais": m["pais"], "owner": m["owner"], "score": float(score)})
        out.sort(key=lambda r: -r["score"])
        return {"resultados": out[:limite]}

    def t_describir_tabla(self, tabla: str):
        m = self.catalog.get(tabla)
        if not m:
            return {"error": {"code": "tabla_no_encontrada", "mensaje": tabla}}
        return {"tabla": tabla, "capa": m["capa"], "dominio": m["dominio"], "pais": m["pais"], "owner": m["owner"],
                "descripcion": m["descripcion"], "columnas": m["columnas"]}

    def t_muestrear_columna(self, tabla: str, columna: str):
        m = self.catalog.get(tabla)
        if not m or columna not in {c["name"] for c in m["columnas"]}:
            return {"error": {"code": "columna_no_encontrada", "mensaje": f"{tabla}.{columna}"}}
        pat, n = PATTERN_BY_COLUMN.get(columna, ("texto", 50))
        return {"n": 50, "patrones": [{"patron": pat, "conteo": n}], "ejemplos_enmascarados": ["***", "***"]}

    def t_permisos_actuales(self, usuario: str):
        return {"permisos": self.permisos.get(usuario, [])}

    def t_verificar_acceso(self, usuario: str, tabla: str):
        ok = any(p["tabla"] == tabla for p in self.permisos.get(usuario, []))
        return {"permitido": ok, "error": None if ok else "AccessDenied", "columnas_visibles": [], "filas_muestra": 5 if ok else 0,
                "paises_visibles": [], "muestra": []}

    def t_crear_solicitud(self, usuario, tablas, filtro_pais, columnas_excluidas, plazo_dias, proposito, confirmado):
        for t in tablas:
            m = self.catalog.get(t)
            if not m:
                return {"error": {"code": "tabla_no_encontrada", "mensaje": t}}
            if m["capa"] == "bronze":
                return {"id_solicitud": None, "estado": "rechazada", "regla_citada": _regla("R01"), "owner": m["owner"],
                        "resumen": "La capa bronze nunca se otorga a consumidores."}
            if m["pais"] == "multi" and not filtro_pais:
                return {"id_solicitud": None, "estado": "rechazada", "regla_citada": _regla("R02"), "owner": m["owner"],
                        "resumen": "Toda tabla multi-país exige filtro por país."}
        owner = self.catalog[tablas[0]]["owner"]
        resumen = (f"Acceso de {usuario} a {', '.join(tablas)} (país {filtro_pais or 'n/a'}, {plazo_dias} días, "
                   f"excluye {columnas_excluidas or 'nada'}; propósito: {proposito or 'n/a'}). Aprueba: {owner}.")
        if not confirmado:
            return {"id_solicitud": None, "estado": "requiere_confirmacion", "regla_citada": _regla("R06"), "owner": owner, "resumen": resumen}
        sid = f"sol-{next(self._ids):04d}"
        self.solicitudes[sid] = {"id": sid, "usuario": usuario, "tablas": tablas, "filtro_pais": filtro_pais,
                                 "columnas_excluidas": columnas_excluidas, "plazo_dias": plazo_dias, "proposito": proposito,
                                 "estado": "pendiente_owner", "regla_citada": _regla("R06"), "owner": owner, "aprobado_por": None}
        return {"id_solicitud": sid, "estado": "pendiente_owner", "regla_citada": _regla("R06"), "owner": owner, "resumen": resumen}

    def t_proponer_tags(self, tabla, columna, pii, fin_sensible, confianza, justificacion):
        pid = f"prop-{next(self._ids):04d}"
        self.propuestas[pid] = {"id": pid, "tabla": tabla, "columna": columna, "pii": pii, "fin_sensible": fin_sensible,
                                "confianza": confianza, "justificacion": justificacion, "estado": "pendiente_steward"}
        return {"id_propuesta": pid, "estado": "pendiente_steward"}

    def t_ejecutar_grant(self, id_solicitud, aprobado_por):
        s = self.solicitudes.get(id_solicitud)
        if not s or s["estado"] != "aprobada":
            return {"error": {"code": "estado_invalido", "mensaje": "la solicitud no está aprobada"}}
        if aprobado_por != s["owner"]:
            return {"error": {"code": "no_es_owner", "mensaje": "aprobado_por no es el owner de la tabla"}}
        s["estado"] = "ejecutada"
        for t in s["tablas"]:
            self.permisos.setdefault(s["usuario"], []).append(
                {"tabla": t, "filtro": f"pais_iso = '{s['filtro_pais']}'" if s["filtro_pais"] else None,
                 "expira_en": "2099-01-01T00:00:00Z", "id_solicitud": id_solicitud})
        return {"estado": "ejecutada", "filtro_creado": f"filtro_{s['usuario']}_{s['filtro_pais']}", "expira_en": "2099-01-01T00:00:00Z"}

    # --- rutas /admin del servidor MCP (misma semántica que el servidor real)
    async def admin_get(self, path: str, params: dict | None = None) -> dict:
        p = params or {}
        if path == "/admin/solicitudes":
            rows = [s for s in self.solicitudes.values()
                    if (not p.get("owner") or s["owner"] == p["owner"]) and (not p.get("estado") or s["estado"] == p["estado"])
                    and (not p.get("usuario") or s["usuario"] == p["usuario"])]
            return {"solicitudes": copy.deepcopy(rows)}
        if path == "/admin/propuestas":
            rows = [x for x in self.propuestas.values() if not p.get("estado") or x["estado"] == p["estado"]]
            return {"propuestas": copy.deepcopy(rows)}
        if path == "/admin/tablas":
            return {"tablas": [{"tabla": t, "capa": m["capa"], "dominio": m["dominio"], "pais": m["pais"],
                                "owner": m["owner"], "descripcion": m["descripcion"]} for t, m in sorted(self.catalog.items())]}
        if path == "/admin/ficha":
            d = self.t_describir_tabla(p.get("tabla", ""))
            if "error" in d:
                return d
            cols = [{**c, "propuesta": None} for c in d["columnas"]]
            sens = sum(1 for c in cols if c.get("pii", "no") != "no" or c.get("fin_sensible", "no") != "no")
            return {**d, "actualizada_en": None, "columnas": cols,
                    "gobierno": {"columnas": len(cols), "sensibles": sens, "propuestas_abiertas": 0, "al_dia": True},
                    "accesos": [], "uso": {"solicitudes": 0, "por_estado": {}}, "relacionadas": {},
                    "linaje": {"desde": [], "hacia": []}, "alertas": [], "historial": [],
                    "consumo": {"consultas": 0, "bytes": 0, "costo_usd": 0.0, "desde": None, "ultimas": []}}
        return {"error": {"code": "ruta_desconocida", "mensaje": path}}

    async def admin_post(self, path: str, body: dict) -> dict:
        self.calls.append((path, copy.deepcopy(body)))
        if path == "/admin/perfil":
            d = self.t_describir_tabla(body.get("tabla", ""))
            if "error" in d:
                return d
            cols = [c["name"] for c in d["columnas"]]
            return {"tabla": d["tabla"], "filas": 1000, "archivos": 1, "datos_en": None, "columnas": cols,
                    "muestra": [dict.fromkeys(cols, "***")]}
        if path == "/admin/decidir-solicitud":
            s = self.solicitudes.get(body.get("id_solicitud"))
            if not s:
                return {"error": {"code": "solicitud_no_existe", "mensaje": "no existe"}}
            if s["estado"] != "pendiente_owner":
                return {"error": {"code": "estado_invalido", "mensaje": s["estado"]}}
            if body.get("aprobado_por") != s["owner"]:
                return {"error": {"code": "aprobador_invalido", "mensaje": "no es el owner"}}
            s["estado"] = "aprobada" if body.get("aprobar") else "rechazada"
            s["aprobado_por"] = body["aprobado_por"]
            return {"estado": s["estado"]}
        if path == "/admin/decidir-propuesta":
            x = self.propuestas.get(body.get("id_propuesta"))
            if not x:
                return {"error": {"code": "propuesta_no_existe", "mensaje": "no existe"}}
            if x["estado"] != "pendiente_steward":
                return {"error": {"code": "estado_invalido", "mensaje": x["estado"]}}
            if body.get("aprobado_por") != "gob_steward":
                return {"error": {"code": "aprobador_invalido", "mensaje": "no es el steward"}}
            x["estado"] = "aprobada_steward" if body.get("aprobar") else "rechazada"
            if body.get("aprobar"):
                x["pii"] = body.get("pii") or x["pii"]
                x["fin_sensible"] = body.get("fin_sensible") or x["fin_sensible"]
            return {"estado": x["estado"]}
        return {"error": {"code": "ruta_desconocida", "mensaje": path}}

    def t_aplicar_tags(self, id_propuesta, aprobado_por):
        p = self.propuestas.get(id_propuesta)
        if not p or p["estado"] != "aprobada_steward":
            return {"error": {"code": "estado_invalido", "mensaje": "la propuesta no está aprobada por el steward"}}
        if aprobado_por != "gob_steward":
            return {"error": {"code": "no_es_steward", "mensaje": "aprobado_por no es el steward"}}
        p["estado"] = "aplicada"
        return {"estado": "aplicada"}


def _front(text: str) -> dict:
    import yaml

    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            return yaml.safe_load(text[3:end]) or {}
    return {}
