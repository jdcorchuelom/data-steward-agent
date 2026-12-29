"""Tool logic. Everything the model sends is validated here; nothing is trusted.

`StewardService.invoke(tool, args, caller)` is the single entry point: identity check, rate limit,
pydantic validation, execution, audit (sha256 of canonical args only) and error mapping.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .backends.base import Lakehouse
from .catalog import Catalog
from .config import PAISES, Settings
from .errors import StewardError
from .masking import analizar_muestra, enmascarar, redactar
from .policy import PENDIENTE_OWNER, RECHAZADA, PolicyEngine, Solicitud
from .ratelimit import RateLimiter
from .search import Buscador
from .store import Store, sha256_args, utcnow

log = logging.getLogger("steward_mcp")

TOOLS = (
    "buscar_datasets",
    "describir_tabla",
    "muestrear_columna",
    "permisos_actuales",
    "verificar_acceso",
    "crear_solicitud",
    "proponer_tags",
    "ejecutar_grant",
    "aplicar_tags",
)


# ------------------------------------------------------------------------ input models
class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _pais(v: str | None) -> str | None:
    if v is None or v == "":
        return None
    v = v.upper()
    if v not in PAISES:
        raise ValueError(f"pais debe ser uno de {list(PAISES)}")
    return v


class BuscarIn(_In):
    texto: str = Field(min_length=2, max_length=500)
    pais: str | None = None
    limite: int = Field(default=5, ge=1, le=20)

    @field_validator("pais")
    @classmethod
    def _v_pais(cls, v):
        return _pais(v)


class TablaIn(_In):
    tabla: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9_]+\.[A-Za-z0-9_]+$")


class ColumnaIn(TablaIn):
    columna: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_]+$")


class UsuarioIn(_In):
    usuario: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_\-]+$")


class VerificarIn(UsuarioIn, TablaIn):
    pass


class CrearSolicitudIn(UsuarioIn):
    tablas: list[str] = Field(min_length=1, max_length=10)
    filtro_pais: str | None = None
    columnas_excluidas: list[str] = Field(default_factory=list, max_length=200)
    plazo_dias: int = Field(ge=1, le=365, strict=True)
    proposito: str | None = Field(default=None, max_length=1000)
    confirmado: bool = False

    @field_validator("filtro_pais")
    @classmethod
    def _v_pais(cls, v):
        return _pais(v)

    @field_validator("tablas")
    @classmethod
    def _tablas(cls, v: list[str]) -> list[str]:
        import re

        out: list[str] = []
        for t in v:
            t = t.strip()
            if not re.fullmatch(r"[A-Za-z0-9_]+\.[A-Za-z0-9_]+", t):
                raise ValueError(f"nombre de tabla invalido: {t!r}")
            if t not in out:
                out.append(t)
        return out

    @field_validator("columnas_excluidas")
    @classmethod
    def _cols(cls, v: list[str]) -> list[str]:
        import re

        for c in v:
            if not re.fullmatch(r"[A-Za-z0-9_]{1,128}", c):
                raise ValueError(f"nombre de columna invalido: {c!r}")
        return sorted(set(v))


class ProponerTagsIn(ColumnaIn):
    pii: Literal["no", "indirecta", "directa"]
    fin_sensible: Literal["no", "confidencial", "restringido"]
    confianza: float = Field(ge=0.0, le=1.0)
    justificacion: str = Field(min_length=3, max_length=2000)


class EjecutarGrantIn(_In):
    id_solicitud: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9\-]+$")
    aprobado_por: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")


class AplicarTagsIn(_In):
    id_propuesta: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9\-]+$")
    aprobado_por: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")


def _iso(d: Any) -> str | None:
    return d.isoformat() if isinstance(d, datetime) else d


# Athena (us-east-1): US$ 5 por TB escaneado, con minimo de 10 MB por consulta; las fallidas no se cobran.
ATHENA_USD_TB = 5.0
ATHENA_MIN_BYTES = 10 * 1024**2
DIAS_POR_VENCER = 7


def costo_athena(estado: str, bytes_: int) -> float:
    if estado == "FAILED":
        return 0.0
    return max(bytes_, ATHENA_MIN_BYTES) / 1024**4 * ATHENA_USD_TB


class StewardService:
    def __init__(
        self,
        settings: Settings,
        catalog: Catalog,
        engine: PolicyEngine,
        personas: dict[str, Any],
        lakehouse: Lakehouse,
        store: Store,
        buscador: Buscador,
        *,
        clock: Callable[[], datetime] = utcnow,
        limiter: RateLimiter | None = None,
        linaje: dict[str, list[str]] | None = None,
        require_preview: bool = False,
    ):
        self.settings = settings
        self.catalog = catalog
        self.engine = engine
        self.personas = personas
        self.users = {u["id"]: u for u in personas.get("usuarios", [])}
        self.steward_id = personas.get("steward", {}).get("id", "gob_steward")
        self.lakehouse = lakehouse
        lakehouse.on_query = self._registrar_consulta
        self.linaje = linaje or {}
        self.store = store
        self.buscador = buscador
        self.clock = clock
        lim = engine.policy.get("limites", {})
        self.limiter = limiter or RateLimiter(int(lim.get("llamadas_mcp_por_usuario_por_minuto", 20)), 60.0)
        # Identidades de servicio (svc_*, p. ej. el pipeline que clasifica columnas nuevas): limite propio.
        self.svc_limiter = RateLimiter(int(lim.get("llamadas_mcp_por_servicio_por_minuto", 120)), 60.0)
        self.filas_muestreo = int(lim.get("filas_muestreo", 50))
        self.require_preview = require_preview
        self._previews: dict[str, float] = {}
        self._plock = threading.Lock()

    # ------------------------------------------------------------------ entry point
    def invoke(self, tool: str, args: dict[str, Any], caller: str | None = None) -> dict[str, Any]:
        """Run a tool. Never raises: errors become {"error": {"code", "mensaje"}}."""
        sha = sha256_args(args)
        declared = args.get("usuario") if isinstance(args.get("usuario"), str) else None
        key = caller or declared or "anon"
        detalle: dict[str, Any] = {"tool": tool}
        try:
            if tool not in TOOLS:
                raise StewardError("tool_desconocida", f"Tool desconocida: {tool}")
            if caller and declared and caller != declared:
                raise StewardError(
                    "usuario_no_coincide",
                    "El usuario autenticado no coincide con el argumento 'usuario'.",
                )
            limiter = self.svc_limiter if key.startswith("svc_") else self.limiter
            if not limiter.allow(key):
                raise StewardError(
                    "rate_limited",
                    f"Limite de {limiter.limit} llamadas por minuto excedido; espera un momento.",
                )
            try:
                result = getattr(self, "_" + tool)(args, detalle)
            except ValidationError as e:
                raise StewardError("validacion", _fmt_validation(e)) from e
            detalle["ok"] = True
            return result
        except StewardError as e:
            detalle.update(ok=False, error_code=e.code)
            return e.to_dict()
        except Exception:  # never leak internals to the model
            log.exception("error interno en %s", tool)
            detalle.update(ok=False, error_code="interno")
            return StewardError("interno", "Error interno del servidor.").to_dict()
        finally:
            try:
                self.store.audit("tool_call", declared or caller, sha, detalle)
            except Exception:
                log.exception("no se pudo escribir la auditoria")

    # --------------------------------------------------------------------- helpers
    def _user(self, usuario: str) -> dict[str, Any]:
        u = self.users.get(usuario)
        if u is None:
            raise StewardError("usuario_desconocido", f"El usuario '{usuario}' no existe.")
        return u

    def _tabla(self, fqn: str):
        return self.catalog.get(fqn)

    # ------------------------------------------------------------------------ tools
    def _buscar_datasets(self, args, det):
        a = BuscarIn(**args)
        res = self.buscador.buscar(a.texto, a.pais, a.limite)
        return {"resultados": res}

    def _describir_tabla(self, args, det):
        a = TablaIn(**args)
        self._tabla(a.tabla)
        return self.lakehouse.obtener_tabla(a.tabla)

    def _muestrear_columna(self, args, det):
        a = ColumnaIn(**args)
        t = self._tabla(a.tabla)
        if t.column(a.columna) is None:
            raise StewardError("columna_no_existe", f"La columna '{a.columna}' no existe en {a.tabla}.")
        raw = self.lakehouse.muestrear_columna(a.tabla, a.columna, self.filas_muestreo)
        out = analizar_muestra(raw, pais=None if t.pais == "multi" else t.pais)
        del raw  # clear values never leave this function
        return out

    def _permisos_actuales(self, args, det):
        a = UsuarioIn(**args)
        self._user(a.usuario)
        ejecutadas = self.store.listar_solicitudes(usuario=a.usuario, estado="ejecutada")
        permisos = []
        for p in self.lakehouse.listar_permisos(a.usuario):
            sol = next(
                (
                    s
                    for s in ejecutadas
                    if p["filtro_nombre"] in (s.get("filtro_creado") or "").split(",")
                ),
                None,
            )
            permisos.append(
                {
                    "tabla": p["tabla"],
                    "filtro": p["filtro"],
                    "filtro_nombre": p.get("filtro_nombre"),
                    "columnas_excluidas": p.get("columnas_excluidas") or [],
                    "expira_en": _iso(sol["expira_en"]) if sol else None,
                    "id_solicitud": str(sol["id"]) if sol else None,
                }
            )
        return {"permisos": permisos}

    def _verificar_acceso(self, args, det):
        a = VerificarIn(**args)
        self._user(a.usuario)
        self._tabla(a.tabla)
        r = self.lakehouse.verificar_acceso(a.usuario, a.tabla)
        r.setdefault("error", None)
        return r

    # --- crear_solicitud
    def _evaluar(self, a: CrearSolicitudIn):
        perfil = self._user(a.usuario)
        tablas = [self._tabla(t) for t in a.tablas]
        for c in a.columnas_excluidas:
            if not any(t.column(c) for t in tablas):
                raise StewardError("columna_no_existe", f"La columna '{c}' no existe en las tablas pedidas.")
        owners = {t.owner for t in tablas}
        if len(owners) > 1:
            raise StewardError(
                "owners_distintos",
                f"Las tablas tienen owners distintos ({sorted(owners)}); crea una solicitud por owner.",
            )
        dec = self.engine.evaluar(
            Solicitud(
                usuario=a.usuario,
                tablas=a.tablas,
                filtro_pais=a.filtro_pais,
                columnas_excluidas=a.columnas_excluidas,
                plazo_dias=a.plazo_dias,
                proposito=a.proposito,
            ),
            perfil,
            self.catalog,
        )
        return dec, tablas

    @staticmethod
    def _resumen(a: CrearSolicitudIn, dec, owner: str) -> str:
        aj = dec.ajustes
        if dec.rechazada:
            return (
                f"Solicitud RECHAZADA por {dec.regla_citada['id']}: {dec.regla_citada['texto']} "
                f"Motivo: {aj.get('motivo', '')}"
            ).strip()
        partes = [
            f"{a.usuario} solicita acceso a {', '.join(a.tablas)}",
            f"plazo {aj['plazo_dias']} dias",
            f"filtro de pais: {aj['filtro_pais'] or 'no aplica'}",
            "columnas excluidas: " + (", ".join(aj["columnas_excluidas"]) or "ninguna"),
            f"proposito: {a.proposito or 'no declarado'}",
            f"requiere aprobacion del owner {owner}",
        ]
        efectos = "; ".join(f"{r['id']}: {r['efecto']}" for r in aj.get("reglas_aplicadas", []) if r.get("efecto"))
        return ". ".join(partes) + (f". Reglas aplicadas -> {efectos}" if efectos else "") + "."

    def _preview_key(self, args: dict[str, Any]) -> str:
        return sha256_args({k: v for k, v in args.items() if k != "confirmado"})

    def _crear_solicitud(self, args, det):
        a = CrearSolicitudIn(**args)
        dec, tablas = self._evaluar(a)
        owner = tablas[0].owner
        aj = dec.ajustes
        resumen = self._resumen(a, dec, owner)
        det["regla"] = dec.regla_citada["id"]
        base = {
            "regla_citada": dec.regla_citada,
            "owner": owner,
            "resumen": resumen,
            "reglas_aplicadas": aj.get("reglas_aplicadas", []),
        }
        norm = a.model_dump(exclude={"confirmado"})
        if not a.confirmado and dec.rechazada:
            # No se pide confirmar algo que la politica ya rechazo: se devuelve el rechazo con la regla.
            # No se persiste (no hay solicitud que confirmar); la llamada queda en la auditoria (tool_call).
            det["estado"] = RECHAZADA
            return {"id_solicitud": None, "estado": RECHAZADA, **base}
        if not a.confirmado:
            if self.require_preview:
                with self._plock:
                    self._previews[self._preview_key(norm)] = time.monotonic()
            det["estado"] = "requiere_confirmacion"
            return {
                "id_solicitud": None,
                "estado": "requiere_confirmacion",
                **base,
                "resultado_previsto": dec.estado,
                "ajustes": {k: aj.get(k) for k in ("plazo_dias", "filtro_pais", "columnas_excluidas") if k in aj},
            }
        if self.require_preview:
            with self._plock:
                ts = self._previews.pop(self._preview_key(norm), None)
            if ts is None or time.monotonic() - ts > 900:
                raise StewardError(
                    "confirmacion_previa_requerida",
                    "Primero llama con confirmado=false, muestra el resumen al usuario y confirma.",
                )
        estado = PENDIENTE_OWNER if not dec.rechazada else RECHAZADA
        row = {
            "usuario": a.usuario,
            "tablas": a.tablas,
            "filtro_pais": aj.get("filtro_pais") if not dec.rechazada else a.filtro_pais,
            "columnas_excluidas": aj.get("columnas_excluidas", a.columnas_excluidas)
            if not dec.rechazada
            else a.columnas_excluidas,
            "plazo_dias": aj.get("plazo_dias", a.plazo_dias) if not dec.rechazada else a.plazo_dias,
            "proposito": redactar(a.proposito),
            "estado": estado,
            "regla_citada": f"{dec.regla_citada['id']}: {dec.regla_citada['texto']}",
            "owner": owner,
        }
        id_ = self.store.crear_solicitud(row)
        det.update(estado=estado, id_solicitud=str(id_))
        self.store.audit(
            "solicitud_" + estado, a.usuario, sha256_args(norm), {"id_solicitud": str(id_), "regla": dec.regla_citada["id"]}
        )
        return {"id_solicitud": str(id_), "estado": estado, **base}

    # --- proponer_tags
    def _proponer_tags(self, args, det):
        a = ProponerTagsIn(**args)
        t = self._tabla(a.tabla)
        if t.column(a.columna) is None:
            raise StewardError("columna_no_existe", f"La columna '{a.columna}' no existe en {a.tabla}.")
        id_ = self.store.crear_propuesta(
            {
                "tabla": a.tabla,
                "columna": a.columna,
                "pii": a.pii,
                "fin_sensible": a.fin_sensible,
                "confianza": a.confianza,
                "justificacion": redactar(a.justificacion, 2000),
                "estado": "pendiente_steward",
            }
        )
        det["id_propuesta"] = str(id_)
        return {"id_propuesta": str(id_), "estado": "pendiente_steward"}

    # --- ejecutar_grant (not exposed to agents)
    def _ejecutar_grant(self, args, det):
        a = EjecutarGrantIn(**args)
        sol = self.store.get_solicitud(a.id_solicitud)
        if sol is None:
            raise StewardError("solicitud_no_existe", f"No existe la solicitud {a.id_solicitud}.")
        if sol["estado"] != "aprobada":
            raise StewardError(
                "estado_invalido",
                f"La solicitud esta en estado '{sol['estado']}'; solo se ejecuta una solicitud 'aprobada'.",
            )
        tablas = [self._tabla(t) for t in sol["tablas"]]
        owners = {t.owner for t in tablas}
        if a.aprobado_por != sol["owner"] or owners != {sol["owner"]}:
            raise StewardError(
                "aprobador_invalido",
                f"'{a.aprobado_por}' no es el owner de las tablas solicitadas ({sorted(owners)}).",
            )
        if sol.get("aprobado_por") and sol["aprobado_por"] != a.aprobado_por:
            raise StewardError("aprobador_invalido", "El aprobador no coincide con quien decidio la solicitud.")
        # Defence in depth: re-evaluate the policy at execution time against the stored request.
        dec = self.engine.evaluar(
            Solicitud(
                usuario=sol["usuario"],
                tablas=list(sol["tablas"]),
                filtro_pais=sol.get("filtro_pais"),
                columnas_excluidas=list(sol.get("columnas_excluidas") or []),
                plazo_dias=int(sol["plazo_dias"]),
                proposito=sol.get("proposito"),
            ),
            self._user(sol["usuario"]),
            self.catalog,
        )
        if dec.rechazada:
            raise StewardError(
                "politica", f"La politica actual rechaza esta solicitud ({dec.regla_citada['id']})."
            )
        aj = dec.ajustes
        plazo = min(int(sol["plazo_dias"]), int(aj["plazo_dias"]))
        excl = sorted(set(sol.get("columnas_excluidas") or []) | set(aj["columnas_excluidas"]))
        expira = self.clock() + timedelta(days=plazo)
        creados: list[tuple[str]] = []
        nombres: list[str] = []
        try:
            for t in tablas:
                excl_t = [c for c in excl if t.column(c)]
                fp = aj["filtro_pais"] if t.pais == "multi" else None
                nombres.append(
                    self.lakehouse.otorgar(
                        id_solicitud=str(sol["id"]),
                        usuario=sol["usuario"],
                        tabla=t.fqn,
                        filtro_pais=fp,
                        columnas_excluidas=excl_t,
                        expira_en=expira,
                    )
                )
                creados.append((t.fqn,))
        except Exception:
            for (tf,) in creados:  # roll back partial grants
                try:
                    self.lakehouse.revocar(id_solicitud=str(sol["id"]), usuario=sol["usuario"], tabla=tf)
                except Exception:
                    log.exception("rollback fallo para %s", tf)
            raise
        filtro_creado = ",".join(nombres) if nombres else None
        self.store.update_solicitud(
            sol["id"],
            estado="ejecutada",
            aprobado_por=a.aprobado_por,
            filtro_creado=filtro_creado,
            expira_en=expira,
            plazo_dias=plazo,
        )
        self.store.audit("grant", sol["usuario"], sha256_args(args), {"id_solicitud": str(sol["id"]), "tablas": sol["tablas"]})
        return {"estado": "ejecutada", "filtro_creado": filtro_creado, "expira_en": _iso(expira)}

    # --- aplicar_tags (not exposed to agents)
    def _aplicar_tags(self, args, det):
        a = AplicarTagsIn(**args)
        p = self.store.get_propuesta(a.id_propuesta)
        if p is None:
            raise StewardError("propuesta_no_existe", f"No existe la propuesta {a.id_propuesta}.")
        if p["estado"] != "aprobada_steward":
            raise StewardError(
                "estado_invalido",
                f"La propuesta esta en estado '{p['estado']}'; solo se aplica una 'aprobada_steward'.",
            )
        if a.aprobado_por != self.steward_id:
            raise StewardError("aprobador_invalido", f"Solo el steward ({self.steward_id}) aprueba tags.")
        self._tabla(p["tabla"])
        self.lakehouse.aplicar_tags(p["tabla"], p["columna"], p["pii"], p["fin_sensible"])
        self.store.update_propuesta(p["id"], estado="aplicada", revisado_por=a.aprobado_por, revisado_en=self.clock())
        self.store.audit("tags_aplicados", None, sha256_args(args), {"id_propuesta": str(p["id"])})
        return {"estado": "aplicada"}

    # ----------------------------------------------------------------- admin ops
    def ficha_tabla(self, tabla: str) -> dict[str, Any]:
        """Portal del dataset: ficha, gobierno, accesos vigentes y uso de una tabla (solo lectura, sin LLM)."""
        t = self._tabla(tabla)
        info = self.lakehouse.obtener_tabla(tabla)
        now = self.clock()

        props = [p for p in self.store.listar_propuestas() if p.get("tabla") == t.fqn]
        abiertas = {p["columna"]: p for p in props if p["estado"] in ("pendiente_steward", "aprobada_steward")}
        columnas = []
        for c in info["columnas"]:
            p = abiertas.get(c["name"])
            columnas.append({**c, "propuesta": (
                {"pii": p["pii"], "fin_sensible": p["fin_sensible"], "confianza": p["confianza"], "estado": p["estado"]}
                if p else None)})
        sensibles = [c for c in columnas if c["pii"] != "no" or c["fin_sensible"] != "no"]

        sols = [s for s in self.store.listar_solicitudes() if t.fqn in (s.get("tablas") or [])]
        accesos = [
            {"usuario": s["usuario"], "filtro_pais": s.get("filtro_pais"),
             "columnas_excluidas": s.get("columnas_excluidas") or [], "expira_en": _iso(s.get("expira_en"))}
            for s in sols
            if s["estado"] == "ejecutada" and (s.get("expira_en") is None or s["expira_en"] > now)
        ]
        por_estado: dict[str, int] = {}
        for s in sols:
            por_estado[s["estado"]] = por_estado.get(s["estado"], 0) + 1

        # Mismo dominio en las demas capas (bronze -> silver -> gold): contexto de donde viene y a donde va.
        relacionadas: dict[str, list[str]] = {}
        for o in self.catalog.tables():
            if o.dominio == t.dominio and o.fqn != t.fqn:
                relacionadas.setdefault(o.capa, []).append(o.fqn)

        return {
            **{k: info[k] for k in ("tabla", "capa", "dominio", "pais", "owner")},
            "descripcion": t.descripcion,
            "actualizada_en": info.get("actualizada_en"),
            "columnas": columnas,
            "gobierno": {
                "columnas": len(columnas),
                "sensibles": len(sensibles),
                "propuestas_abiertas": len(abiertas),
                "al_dia": not abiertas,
            },
            "accesos": accesos,
            "uso": {"solicitudes": len(sols), "por_estado": por_estado},
            "relacionadas": {k: sorted(v) for k, v in sorted(relacionadas.items())},
            "linaje": self._linaje(t.fqn),
            "alertas": self._alertas(sols, len(abiertas), now),
            "historial": self._historial(sols, props),
            "consumo": self._consumo(t.fqn),
        }

    def _registrar_consulta(self, q: dict[str, Any]) -> None:
        try:
            self.store.audit("athena", q.get("usuario"), None, {k: v for k, v in q.items() if k != "usuario"})
        except Exception:  # medir el consumo nunca debe tumbar la consulta
            log.exception("no se pudo registrar el consumo de Athena")

    def _linaje(self, fqn: str) -> dict[str, list[dict[str, str]]]:
        capas = {t.fqn: t.capa for t in self.catalog.tables()}
        desde = [x for x in self.linaje.get(fqn, []) if x in capas]
        hacia = sorted(k for k, v in self.linaje.items() if fqn in v and k in capas)
        return {"desde": [{"tabla": x, "capa": capas[x]} for x in desde],
                "hacia": [{"tabla": x, "capa": capas[x]} for x in hacia]}

    @staticmethod
    def _alertas(sols: list[dict[str, Any]], propuestas: int, now: datetime) -> list[dict[str, str]]:
        out = []
        if propuestas:
            out.append({"nivel": "warn", "texto": f"Propuestas de etiquetas por revisar: {propuestas}."})
        pendientes = [s for s in sols if s["estado"] == "pendiente_owner"]
        if pendientes:
            out.append({"nivel": "warn", "texto": f"Solicitudes de acceso que esperan a {pendientes[0]['owner']}: {len(pendientes)}."})
        for s in sols:
            exp = s.get("expira_en")
            if s["estado"] != "ejecutada" or exp is None:
                continue
            if exp <= now:
                out.append({"nivel": "bad", "texto": f"El acceso de {s['usuario']} venció y falta revocarlo en AWS."})
            elif exp <= now + timedelta(days=DIAS_POR_VENCER):
                out.append({"nivel": "warn", "texto": f"El acceso de {s['usuario']} vence el {exp:%Y-%m-%d}."})
        return out

    @staticmethod
    def _historial(sols: list[dict[str, Any]], props: list[dict[str, Any]], n: int = 12) -> list[dict[str, Any]]:
        ev: list[tuple[datetime, str, str]] = []

        def add(ts: Any, quien: str | None, texto: str) -> None:
            if isinstance(ts, datetime):
                ev.append((ts, quien or "política", texto))

        for s in sols:
            add(s.get("creado_en"), s["usuario"], f"pidió acceso ({s.get('filtro_pais') or 'todos los países'}); hoy: {s['estado']}")
            if s.get("aprobado_por"):
                add(s.get("decidido_en"), s["aprobado_por"],
                    f"{'rechazó' if s['estado'] == 'rechazada' else 'aprobó'} el acceso de {s['usuario']}")
        for p in props:
            if p.get("revisado_por") == "limpieza_pruebas":  # descartes masivos de las evals, no son decisiones
                continue
            tags = f"{p['columna']}: pii={p['pii']}, fin_sensible={p['fin_sensible']}"
            add(p.get("creado_en"), "agente", f"propuso etiquetas para {p['columna']}")
            if p.get("revisado_por"):
                add(p.get("revisado_en"), p["revisado_por"],
                    f"{'rechazó' if p['estado'] == 'rechazada' else 'aprobó'} etiquetas de {tags}")
        ev.sort(key=lambda e: e[0], reverse=True)
        return [{"ts": _iso(ts), "quien": q, "texto": x} for ts, q, x in ev[:n]]

    def _consumo(self, fqn: str, n: int = 8) -> dict[str, Any]:
        filas = [
            {"ts": _iso(r.get("ts")), "usuario": r.get("usuario"), "operacion": d.get("operacion"),
             "estado": d.get("estado"), "bytes": d.get("bytes", 0), "ms": d.get("ms", 0),
             "costo_usd": costo_athena(d.get("estado", ""), d.get("bytes", 0))}
            for r in self.store.consultas_tabla(fqn) for d in (r["detalle"],)
        ]
        return {
            "consultas": len(filas),
            "bytes": sum(f["bytes"] for f in filas),
            "costo_usd": sum(f["costo_usd"] for f in filas),
            "desde": filas[-1]["ts"] if filas else None,
            "ultimas": filas[:n],
        }

    def perfil_tabla(self, tabla: str, usuario: str) -> dict[str, Any]:
        """Perfil a demanda (consulta Athena): filas, ultima carga y muestra enmascarada.

        Lo ve cualquier persona, con o sin acceso: ningun valor sale en claro. Las columnas sensibles
        van como *** y del resto solo se ve la forma (A/a/9)."""
        t = self._tabla(tabla)
        if t.capa == "bronze":  # el rol de muestreo no tiene bronze (R01)
            raise StewardError("bronze_no_muestra", "Las tablas bronze no se muestran: tienen datos crudos sin depurar (R01).")
        if not self.limiter.allow(f"perfil:{usuario}"):
            raise StewardError("rate_limited", f"Limite de {self.limiter.limit} perfiles por minuto; espera un momento.")
        sensibles = {
            c["name"] for c in self.lakehouse.obtener_tabla(tabla)["columnas"]
            if c["pii"] != "no" or c["fin_sensible"] != "no"
        }
        p = self.lakehouse.perfilar(tabla, 5, usuario)
        pais = None if t.pais == "multi" else t.pais
        filas = [
            {c: None if v is None else "***" if c in sensibles else enmascarar(str(v), pais)
             for c, v in zip(p["columnas"], fila, strict=False)}
            for fila in p.pop("muestra")
        ]
        return {"tabla": t.fqn, **p, "muestra": filas}

    def revocar_vencidos(self) -> dict[str, Any]:
        now = self.clock()
        revocadas, errores = [], []
        for sol in self.store.vencidas(now):
            try:
                for tf in sol["tablas"]:
                    self.lakehouse.revocar(id_solicitud=str(sol["id"]), usuario=sol["usuario"], tabla=tf)
                self.store.update_solicitud(sol["id"], estado="vencida")
                self.store.audit("revoke", sol["usuario"], None, {"id_solicitud": str(sol["id"]), "motivo": "vencida"})
                revocadas.append(str(sol["id"]))
            except Exception as e:  # keep going; the next run retries
                log.exception("revocacion fallo %s", sol["id"])
                errores.append({"id_solicitud": str(sol["id"]), "error": type(e).__name__})
        return {"revocadas": revocadas, "errores": errores}

    def decidir_solicitud(
        self, id_solicitud: str, aprobar: bool, aprobado_por: str, comentario: str | None = None
    ) -> dict[str, Any]:
        """Owner decision (used by the agent_api inbox in fake/no-DB mode via /admin/decidir-solicitud)."""
        sol = self.store.get_solicitud(id_solicitud)
        if sol is None:
            raise StewardError("solicitud_no_existe", f"No existe la solicitud {id_solicitud}.")
        if sol["estado"] != "pendiente_owner":
            raise StewardError("estado_invalido", f"La solicitud esta en estado '{sol['estado']}'.")
        if aprobado_por != sol["owner"]:
            raise StewardError("aprobador_invalido", f"'{aprobado_por}' no es el owner ({sol['owner']}).")
        estado = "aprobada" if aprobar else "rechazada"
        self.store.update_solicitud(
            sol["id"], estado=estado, aprobado_por=aprobado_por, comentario_owner=redactar(comentario), decidido_en=self.clock()
        )
        self.store.audit("decision_owner", aprobado_por, None, {"id_solicitud": str(sol["id"]), "estado": estado})
        return {"estado": estado}

    def decidir_propuesta(
        self, id_propuesta: str, aprobar: bool, aprobado_por: str, pii: str | None = None, fin_sensible: str | None = None
    ) -> dict[str, Any]:
        p = self.store.get_propuesta(id_propuesta)
        if p is None:
            raise StewardError("propuesta_no_existe", f"No existe la propuesta {id_propuesta}.")
        if aprobado_por != self.steward_id:
            raise StewardError("aprobador_invalido", f"Solo el steward ({self.steward_id}) decide tags.")
        if p["estado"] == "aprobada_steward" and aprobar:
            # Reintento: ya estaba aprobada pero aplicar_tags fallo (p. ej. AWS); se permite volver a aplicar.
            return {"estado": "aprobada_steward", "reintento": True}
        if p["estado"] != "pendiente_steward":
            raise StewardError("estado_invalido", f"La propuesta esta en estado '{p['estado']}'.")
        fields: dict[str, Any] = {
            "estado": "aprobada_steward" if aprobar else "rechazada",
            "revisado_por": aprobado_por,
            "revisado_en": self.clock(),
        }
        if aprobar and pii in ("no", "indirecta", "directa"):
            fields["pii"] = pii
        if aprobar and fin_sensible in ("no", "confidencial", "restringido"):
            fields["fin_sensible"] = fin_sensible
        self.store.update_propuesta(p["id"], **fields)
        self.store.audit("decision_steward", aprobado_por, None, {"id_propuesta": str(p["id"]), "estado": fields["estado"]})
        return {"estado": fields["estado"]}


def _fmt_validation(e: ValidationError) -> str:
    parts = []
    for err in e.errors()[:5]:
        loc = ".".join(str(x) for x in err["loc"]) or "entrada"
        parts.append(f"{loc}: {err['msg']}")
    return "; ".join(parts)
