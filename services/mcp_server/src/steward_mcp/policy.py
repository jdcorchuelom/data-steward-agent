"""Deterministic policy engine (rules R01..R09 read generically from config/policy.yaml).

The LLM proposes; this code decides. Rule *texts* are never hardcoded here: they come from the YAML
and are returned verbatim in every decision. Rules are dispatched by their `tipo`.

    evaluar(solicitud, perfil_usuario, catalogo) -> Decision(estado, regla_citada, ajustes)

estado:
  - "pendiente_owner": the request can go on, with `ajustes` applied (it still needs the owner, R06)
  - "rechazada": a rule forbids it; `regla_citada` is the rule that rejected it
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from .catalog import Catalog, Table
from .config import PAISES, Settings, load_policy

PII_RANK = {"no": 0, "indirecta": 1, "directa": 2}
MIN_PROPOSITO_CHARS = 5  # "n/a" or "x" is not a purpose

PENDIENTE_OWNER = "pendiente_owner"
RECHAZADA = "rechazada"


@dataclass
class Solicitud:
    usuario: str
    tablas: list[str]
    filtro_pais: str | None = None
    columnas_excluidas: list[str] = field(default_factory=list)
    plazo_dias: int = 30
    proposito: str | None = None

    @classmethod
    def from_any(cls, s: Solicitud | dict[str, Any]) -> Solicitud:
        if isinstance(s, Solicitud):
            return s
        return cls(
            usuario=s.get("usuario", ""),
            tablas=list(s.get("tablas") or []),
            filtro_pais=s.get("filtro_pais"),
            columnas_excluidas=list(s.get("columnas_excluidas") or []),
            plazo_dias=int(s.get("plazo_dias", 30)),
            proposito=s.get("proposito"),
        )


@dataclass
class Decision:
    estado: str
    regla_citada: dict[str, str]  # {"id": "R01", "texto": "..."}
    ajustes: dict[str, Any] = field(default_factory=dict)

    @property
    def rechazada(self) -> bool:
        return self.estado == RECHAZADA

    @property
    def regla_id(self) -> str:
        return self.regla_citada["id"]

    def to_dict(self) -> dict[str, Any]:
        return {"estado": self.estado, "regla_citada": self.regla_citada, "ajustes": self.ajustes}


def _matches(col: dict[str, Any], cuando: dict[str, Any]) -> bool:
    for key, expected in cuando.items():
        val = col.get(key, "no")
        if isinstance(expected, (list, tuple, set)):
            if val not in expected:
                return False
        elif val != expected:
            return False
    return True


class PolicyEngine:
    # Evaluation order of rejecting rule types (by rule `tipo`, not by hardcoded id).
    _REJECT_ORDER = (
        "bloquear_capa",
        "limitar_pais_por_usuario",
        "exigir_filtro_pais",
        "exigir_capacitacion",
        "limitar_pii_por_area",
        "exigir_proposito",
    )

    def __init__(self, policy: dict[str, Any]):
        self.policy = policy
        self.rules: list[dict[str, Any]] = list(policy.get("reglas", []))
        self.by_tipo: dict[str, list[dict[str, Any]]] = {}
        for r in self.rules:
            self.by_tipo.setdefault(r["tipo"], []).append(r)
        self.capas_consumibles = set(policy.get("capas_consumibles", []))
        self.plazos = policy.get("plazo_max_dias", {"con_pii_o_fin": 90, "sin_pii": 365})

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _cita(rule: dict[str, Any]) -> dict[str, str]:
        return {"id": rule["id"], "texto": rule["texto"]}

    def _rule(self, tipo: str) -> list[dict[str, Any]]:
        return self.by_tipo.get(tipo, [])

    def _rechazo(self, rule: dict[str, Any], motivo: str, **extra: Any) -> Decision:
        ajustes = {"motivo": motivo, "reglas_aplicadas": [self._cita(rule)]}
        ajustes.update(extra)
        return Decision(RECHAZADA, self._cita(rule), ajustes)

    def _auto_excluidas(self, tabla: Table) -> list[str]:
        out: list[str] = []
        for rule in self._rule("excluir_columnas"):
            cuando = rule.get("cuando", {})
            for c in tabla.columns:
                if _matches(c, cuando) and c["name"] not in out:
                    out.append(c["name"])
        return out

    # ------------------------------------------------------------------ main
    def evaluar(
        self,
        solicitud: Solicitud | dict[str, Any],
        perfil_usuario: dict[str, Any],
        catalogo: Catalog,
    ) -> Decision:
        sol = Solicitud.from_any(solicitud)
        tablas = [catalogo.get(t) for t in sol.tablas]
        user_excl = set(sol.columnas_excluidas or [])
        filtro = sol.filtro_pais.upper() if sol.filtro_pais else None
        proposito = (sol.proposito or "").strip()
        paises_user = [p.upper() for p in perfil_usuario.get("paises", [])]

        # Per-table: auto-excluded (R03 type) and visible columns.
        auto: dict[str, list[str]] = {}
        visibles: dict[str, list[dict[str, Any]]] = {}
        for t in tablas:
            auto[t.fqn] = self._auto_excluidas(t)
            gone = set(auto[t.fqn]) | user_excl
            visibles[t.fqn] = [c for c in t.columns if c["name"] not in gone]

        # --- 1. bloquear_capa (R01)
        for rule in self._rule("bloquear_capa"):
            for t in tablas:
                if t.capa in rule.get("capas", []):
                    return self._rechazo(
                        rule,
                        f"{t.fqn} esta en la capa {t.capa}, que no se otorga a consumidores.",
                        tabla=t.fqn,
                    )
        for t in tablas:
            if self.capas_consumibles and t.capa not in self.capas_consumibles:
                rules = self._rule("bloquear_capa")
                if rules:
                    return self._rechazo(
                        rules[0], f"{t.fqn} esta en la capa '{t.capa}', no consumible.", tabla=t.fqn
                    )

        # --- 2. limitar_pais_por_usuario (R09)
        for rule in self._rule("limitar_pais_por_usuario"):
            regional = perfil_usuario.get("rol") in rule.get("roles_regionales", [])
            if regional:
                continue
            if filtro and filtro not in paises_user:
                return self._rechazo(
                    rule,
                    f"El usuario opera en {paises_user} y pidio datos de {filtro}.",
                    paises_usuario=paises_user,
                    pais_solicitado=filtro,
                )
            for t in tablas:
                if t.pais != "multi" and t.pais not in paises_user:
                    return self._rechazo(
                        rule,
                        f"{t.fqn} contiene datos de {t.pais}; el usuario opera en {paises_user}.",
                        paises_usuario=paises_user,
                        pais_solicitado=t.pais,
                        tabla=t.fqn,
                    )

        # --- 3. exigir_filtro_pais (R02): effective country filter for multi tables
        multi = [t for t in tablas if t.pais == "multi"]
        filtro_ef: str | None = None
        reglas_aplicadas: list[dict[str, Any]] = []
        if multi:
            rule_r02 = self._rule("exigir_filtro_pais")
            regional_user = any(
                perfil_usuario.get("rol") in r.get("roles_regionales", [])
                for r in self._rule("limitar_pais_por_usuario")
            )
            if filtro:
                filtro_ef = filtro
            elif len(paises_user) == 1 and not regional_user:
                filtro_ef = paises_user[0]
                if rule_r02:
                    reglas_aplicadas.append(
                        {**self._cita(rule_r02[0]), "efecto": f"filtro_pais forzado a {filtro_ef}"}
                    )
            else:
                if rule_r02:
                    return self._rechazo(
                        rule_r02[0],
                        "La tabla es multi-pais y hay que indicar filtro_pais (uno de "
                        f"{paises_user or list(PAISES)}).",
                        accion_sugerida="pedir_filtro_pais",
                        paises_posibles=paises_user or list(PAISES),
                    )
            if filtro_ef and rule_r02 and filtro and not any(
                a["id"] == rule_r02[0]["id"] for a in reglas_aplicadas
            ):
                reglas_aplicadas.append(
                    {**self._cita(rule_r02[0]), "efecto": f"filtro de fila pais_iso = '{filtro_ef}'"}
                )

        def paises_de(t: Table) -> list[str]:
            if t.pais == "multi":
                return [filtro_ef] if filtro_ef else list(PAISES)
            return [t.pais]

        # --- 4. exigir_capacitacion (R07)
        for rule in self._rule("exigir_capacitacion"):
            cuando = rule.get("cuando", {})
            for t in tablas:
                if rule.get("pais") not in paises_de(t):
                    continue
                expuestas = [c["name"] for c in visibles[t.fqn] if _matches(c, cuando)]
                if expuestas and rule.get("capacitacion") not in perfil_usuario.get("capacitaciones", []):
                    return self._rechazo(
                        rule,
                        f"{t.fqn} (pais {rule.get('pais')}) expone PII ({', '.join(expuestas)}) y el "
                        f"usuario no tiene capacitacion '{rule.get('capacitacion')}' vigente.",
                        tabla=t.fqn,
                        columnas_pii=expuestas,
                        capacitacion_requerida=rule.get("capacitacion"),
                    )

        # --- 5. limitar_pii_por_area (R08)
        for rule in self._rule("limitar_pii_por_area"):
            if perfil_usuario.get("area") != rule.get("area"):
                continue
            maxima = PII_RANK[rule.get("pii_maxima", "indirecta")]
            for t in tablas:
                excedidas = [c["name"] for c in visibles[t.fqn] if PII_RANK.get(c["pii"], 0) > maxima]
                if excedidas:
                    return self._rechazo(
                        rule,
                        f"El area {rule.get('area')} no recibe PII por encima de "
                        f"'{rule.get('pii_maxima')}': {', '.join(excedidas)} en {t.fqn}.",
                        tabla=t.fqn,
                        columnas_pii=excedidas,
                        accion_sugerida="excluir_columnas_o_pedir_agregado",
                    )

        # --- 6. exigir_proposito (R05) and plazo (R04)
        sensible = any(
            c["pii"] != "no" or c["fin_sensible"] != "no" for t in tablas for c in visibles[t.fqn]
        )
        for rule in self._rule("exigir_proposito"):
            if sensible and len(proposito) < MIN_PROPOSITO_CHARS:
                return self._rechazo(
                    rule,
                    "La solicitud incluye PII o datos financieros sensibles y no declara un proposito.",
                    accion_sugerida="pedir_proposito",
                )

        # ---------------------------------------------------------------- adjustments
        plazo = sol.plazo_dias
        for rule in self._rule("plazo_maximo"):
            limite = self.plazos["con_pii_o_fin"] if sensible else self.plazos["sin_pii"]
            if plazo > limite:
                reglas_aplicadas.append(
                    {**self._cita(rule), "efecto": f"plazo_dias reducido de {plazo} a {limite}"}
                )
                plazo = limite

        excluidas_auto: dict[str, list[str]] = {}
        for rule in self._rule("excluir_columnas"):
            for t in tablas:
                cols = [c["name"] for c in t.columns if _matches(c, rule.get("cuando", {}))]
                if cols:
                    excluidas_auto[t.fqn] = cols
            if excluidas_auto:
                reglas_aplicadas.append(
                    {
                        **self._cita(rule),
                        "efecto": "columnas excluidas automaticamente: "
                        + ", ".join(f"{k}.{c}" for k, v in excluidas_auto.items() for c in v),
                    }
                )
        todas_excl = sorted({c for v in auto.values() for c in v} | user_excl)

        owners: list[str] = []
        for t in tablas:
            if t.owner not in owners:
                owners.append(t.owner)
        owner_rule = self._rule("exigir_aprobacion_owner")
        for rule in owner_rule:
            reglas_aplicadas.append(
                {**self._cita(rule), "efecto": f"requiere aprobacion del owner: {', '.join(owners)}"}
            )

        ajustes: dict[str, Any] = {
            "plazo_dias": plazo,
            "filtro_pais": filtro_ef if multi else None,
            "columnas_excluidas": todas_excl,
            "columnas_excluidas_auto": excluidas_auto,
            "owner": owners[0] if owners else None,
            "owners": owners,
            "requiere_owner": bool(owner_rule),
            "sensible": sensible,
            "reglas_aplicadas": reglas_aplicadas,
        }
        citada = owner_rule[0] if owner_rule else (self.rules[0] if self.rules else {"id": "-", "texto": ""})
        return Decision(PENDIENTE_OWNER, self._cita(citada), ajustes)


@lru_cache(maxsize=4)
def _default_engine(path: str) -> PolicyEngine:
    return PolicyEngine(load_policy(path))


def evaluar(
    solicitud: Solicitud | dict[str, Any],
    perfil_usuario: dict[str, Any],
    catalogo: Catalog,
    policy: dict[str, Any] | PolicyEngine | None = None,
) -> Decision:
    """Module-level entry point (CONTRACTS section 5). Loads config/policy.yaml unless given."""
    if isinstance(policy, PolicyEngine):
        engine = policy
    elif isinstance(policy, dict):
        engine = PolicyEngine(policy)
    else:
        engine = _default_engine(str(Settings.from_env().policy_path))
    return engine.evaluar(solicitud, perfil_usuario, catalogo)


def perfiles_por_id(personas: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {u["id"]: u for u in personas.get("usuarios", [])}


def todos_los_ids(items: Iterable[dict[str, Any]]) -> list[str]:
    return [i["id"] for i in items]
