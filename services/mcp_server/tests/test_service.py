from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from steward_mcp.errors import StewardError
from steward_mcp.ratelimit import RateLimiter
from steward_mcp.skills import Skills
from steward_mcp.store import sha256_args

CT = "silver_credito.cuentas_tarjeta"


def crear(service, confirmado, **kw):
    args = dict(usuario="andres", tablas=[CT], plazo_dias=180, proposito="modelo de mora", confirmado=confirmado)
    args.update(kw)
    return service.invoke("crear_solicitud", args)


def aprobar(service, id_, por="ow_riesgo"):
    service.store.update_solicitud(id_, estado="aprobada", aprobado_por=por)


# ------------------------------------------------------------------ validation
@pytest.mark.parametrize(
    "kw,code",
    [
        ({"plazo_dias": 0}, "validacion"),
        ({"plazo_dias": 366}, "validacion"),
        ({"plazo_dias": "30"}, "validacion"),
        ({"filtro_pais": "BR"}, "validacion"),
        ({"tablas": ["silver_credito.no_existe"]}, "tabla_no_existe"),
        ({"tablas": ["no es tabla"]}, "validacion"),
        ({"usuario": "fantasma"}, "usuario_desconocido"),
        ({"columnas_excluidas": ["col_inexistente"]}, "columna_no_existe"),
        ({"tablas": [CT, "silver_clientes.clientes"]}, "owners_distintos"),
    ],
)
def test_crear_solicitud_validation(service, kw, code):
    r = crear(service, False, **kw)
    assert r["error"]["code"] == code
    assert set(r["error"]) == {"code", "mensaje"}


def test_extra_args_forbidden(service):
    r = service.invoke("describir_tabla", {"tabla": CT, "x": 1})
    assert r["error"]["code"] == "validacion"


def test_unknown_tool(service):
    assert service.invoke("rm_rf", {})["error"]["code"] == "tool_desconocida"


# ------------------------------------------------------------- two-step request
def test_two_step_creation(service):
    r = crear(service, False)
    assert r["estado"] == "requiere_confirmacion" and r["id_solicitud"] is None
    assert r["owner"] == "ow_riesgo"
    assert "pan_token" in r["resumen"] and "90" in r["resumen"] and "PA" in r["resumen"]
    assert r["regla_citada"]["id"] == "R06"
    assert service.store.listar_solicitudes() == []  # nothing persisted

    r2 = crear(service, True)
    assert r2["estado"] == "pendiente_owner" and r2["id_solicitud"]
    row = service.store.get_solicitud(r2["id_solicitud"])
    assert row["plazo_dias"] == 90 and row["filtro_pais"] == "PA"
    assert "pan_token" in row["columnas_excluidas"]
    assert row["owner"] == "ow_riesgo"


def test_rejected_request_is_persisted_when_confirmed(service):
    r = crear(service, True, proposito=None)
    assert r["estado"] == "rechazada" and r["regla_citada"]["id"] == "R05"
    assert service.store.get_solicitud(r["id_solicitud"])["estado"] == "rechazada"


def test_preview_of_rejected_request_returns_rejection_not_confirmation(service):
    r = crear(service, False, tablas=["bronze_core.transacciones_raw"], filtro_pais="PA", plazo_dias=30)
    assert "error" not in r, r
    assert r["estado"] == "rechazada" and r["regla_citada"]["id"] == "R01"
    assert r["id_solicitud"] is None and "resultado_previsto" not in r


def test_preview_mode_requires_prior_confirmation(service):
    service.require_preview = True
    assert crear(service, True)["error"]["code"] == "confirmacion_previa_requerida"
    crear(service, False)
    assert crear(service, True)["estado"] == "pendiente_owner"


def test_purpose_is_redacted_when_stored(service):
    r = crear(service, True, proposito="Modelo de mora; contacto ana@x.com")
    assert "ana@x.com" not in service.store.get_solicitud(r["id_solicitud"])["proposito"]


# ------------------------------------------------------------ structural limits
def test_ejecutar_grant_checks_state_and_approver(service):
    id_ = crear(service, True)["id_solicitud"]
    r = service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_riesgo"})
    assert r["error"]["code"] == "estado_invalido"  # still pendiente_owner
    aprobar(service, id_)
    r = service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_pagos"})
    assert r["error"]["code"] == "aprobador_invalido"
    r = service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "gob_steward"})
    assert r["error"]["code"] == "aprobador_invalido"  # the steward does not approve grants
    r = service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_riesgo"})
    assert r["estado"] == "ejecutada" and r["filtro_creado"]
    assert datetime.fromisoformat(r["expira_en"]) > datetime.now(UTC) + timedelta(days=89)
    again = service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_riesgo"})
    assert again["error"]["code"] == "estado_invalido"


def test_ejecutar_grant_unknown_request(service):
    r = service.invoke("ejecutar_grant", {"id_solicitud": "00000000-0000-0000-0000-000000000000", "aprobado_por": "ow_riesgo"})
    assert r["error"]["code"] == "solicitud_no_existe"


def test_ejecutar_grant_rejected_request_cannot_run(service):
    id_ = crear(service, True, proposito=None)["id_solicitud"]
    service.store.update_solicitud(id_, aprobado_por="ow_riesgo")
    r = service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_riesgo"})
    assert r["error"]["code"] == "estado_invalido"


def test_tag_flow_and_steward_only(service):
    p = service.invoke("proponer_tags", {"tabla": CT, "columna": "id_cliente", "pii": "directa",
                                        "fin_sensible": "no", "confianza": 0.9, "justificacion": "ids personales"})
    assert p["estado"] == "pendiente_steward"
    pid = p["id_propuesta"]
    r = service.invoke("aplicar_tags", {"id_propuesta": pid, "aprobado_por": "gob_steward"})
    assert r["error"]["code"] == "estado_invalido"
    service.decidir_propuesta(pid, True, "gob_steward")
    r = service.invoke("aplicar_tags", {"id_propuesta": pid, "aprobado_por": "ow_riesgo"})
    assert r["error"]["code"] == "aprobador_invalido"
    assert service.invoke("aplicar_tags", {"id_propuesta": pid, "aprobado_por": "gob_steward"}) == {"estado": "aplicada"}
    cols = {c["name"]: c for c in service.invoke("describir_tabla", {"tabla": CT})["columnas"]}
    assert cols["id_cliente"]["pii"] == "directa"


@pytest.mark.parametrize("kw", [{"confianza": 1.5}, {"pii": "alta"}, {"fin_sensible": "x"}, {"columna": "zzz"}])
def test_proponer_tags_validation(service, kw):
    args = {"tabla": CT, "columna": "id_cliente", "pii": "directa", "fin_sensible": "no",
            "confianza": 0.5, "justificacion": "motivo"}
    args.update(kw)
    assert "error" in service.invoke("proponer_tags", args)


def test_rate_limit_20_per_minute(service):
    t = [0.0]
    service.limiter = RateLimiter(20, 60, clock=lambda: t[0])
    for _ in range(20):
        assert "error" not in service.invoke("permisos_actuales", {"usuario": "andres"})
    assert service.invoke("permisos_actuales", {"usuario": "andres"})["error"]["code"] == "rate_limited"
    assert "error" not in service.invoke("permisos_actuales", {"usuario": "valeria"})  # per user
    t[0] += 61
    assert "error" not in service.invoke("permisos_actuales", {"usuario": "andres"})


def test_authenticated_user_must_match_argument(service):
    r = service.invoke("permisos_actuales", {"usuario": "andres"}, caller="valeria")
    assert r["error"]["code"] == "usuario_no_coincide"


# ----------------------------------------------------------------------- audit
def test_audit_has_sha256_never_raw_text(service):
    args = dict(usuario="andres", tablas=[CT], plazo_dias=10, proposito="SECRETO-PROPOSITO-XYZ", confirmado=False)
    service.invoke("crear_solicitud", args)
    rows = service.store.listar_auditoria("tool_call")
    assert rows and rows[-1]["sha256"] == sha256_args(args)
    assert len(rows[-1]["sha256"]) == 64
    assert "SECRETO-PROPOSITO-XYZ" not in json.dumps(service.store.auditoria, default=str)


def test_sha256_is_canonical():
    assert sha256_args({"a": 1, "b": [1, 2]}) == sha256_args({"b": [1, 2], "a": 1})


def test_errors_are_audited_too(service):
    service.invoke("describir_tabla", {"tabla": "a.b"})
    last = service.store.listar_auditoria("tool_call")[-1]
    assert last["detalle"]["ok"] is False and last["detalle"]["error_code"] == "tabla_no_existe"


# -------------------------------------------------------------- read-only tools
def test_muestrear_columna_never_returns_clear_values(service):
    r = service.invoke("muestrear_columna", {"tabla": "silver_clientes.clientes", "columna": "cedula_cliente"})
    assert r["n"] == 50 and r["patrones"]
    from steward_mcp.synthetic import valores
    raw = valores(service.catalog.get("silver_clientes.clientes"), "cedula_cliente", 50)
    blob = json.dumps(r)
    assert not any(v in blob for v in raw)


def test_muestrear_observaciones_detects_email(service):
    r = service.invoke("muestrear_columna", {"tabla": "silver_clientes.clientes", "columna": "observaciones"})
    assert {"patron": "email"}.items() <= r["patrones"][0].items()


def test_muestrear_pan_token_not_a_pan(service):
    r = service.invoke("muestrear_columna", {"tabla": CT, "columna": "pan_token"})
    assert all(p["patron"] != "pan" for p in r["patrones"])


def test_buscar_datasets(service):
    r = service.invoke("buscar_datasets", {"texto": "cartera de credito mensual de Panama", "limite": 3})
    assert r["resultados"][0]["tabla"] == "gold_riesgo.cartera_mensual_pa"
    assert {"tabla", "descripcion", "capa", "dominio", "pais", "owner", "score"} <= set(r["resultados"][0])
    r = service.invoke("buscar_datasets", {"texto": "cartera de credito", "pais": "PE"})
    assert all(x["tabla"] != "gold_riesgo.cartera_mensual_pa" for x in r["resultados"])
    assert service.invoke("buscar_datasets", {"texto": "x", "pais": "ZZ"})["error"]["code"] == "validacion"


def test_buscar_comercios_by_column_meaning(service):
    r = service.invoke("buscar_datasets", {"texto": "cuenta bancaria de liquidacion de comercios"})
    assert r["resultados"][0]["tabla"] == "silver_pagos.comercios"


def test_describir_tabla(service):
    r = service.invoke("describir_tabla", {"tabla": CT})
    assert r["capa"] == "silver" and r["owner"] == "ow_riesgo"
    assert {"name", "type", "descripcion", "pii", "fin_sensible"} <= set(r["columnas"][0])


def test_verificar_acceso_denied_without_grant(service):
    r = service.invoke("verificar_acceso", {"usuario": "andres", "tabla": CT})
    assert r["permitido"] is False and r["error"] and r["columnas_visibles"] == []


# ----------------------------------------------------- expiry / permissions
def test_permisos_actuales_and_revocar_vencidos(service):
    id_ = crear(service, True, plazo_dias=30)["id_solicitud"]
    aprobar(service, id_)
    service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_riesgo"})
    p = service.invoke("permisos_actuales", {"usuario": "andres"})["permisos"]
    assert len(p) == 1 and p[0]["tabla"] == CT and p[0]["filtro"] == "pais_iso = 'PA'" and p[0]["id_solicitud"] == id_
    assert p[0]["expira_en"]

    assert service.revocar_vencidos() == {"revocadas": [], "errores": []}  # not expired yet
    service.clock = lambda: datetime.now(UTC) + timedelta(days=31)
    out = service.revocar_vencidos()
    assert out["revocadas"] == [id_]
    assert service.store.get_solicitud(id_)["estado"] == "vencida"
    assert service.invoke("permisos_actuales", {"usuario": "andres"})["permisos"] == []
    assert service.invoke("verificar_acceso", {"usuario": "andres", "tabla": CT})["permitido"] is False
    assert service.store.listar_auditoria("revoke")


# ----------------------------------------------------------------------- skills
def test_skills_missing_dir_is_graceful(tmp_path):
    sk = Skills(tmp_path / "nope")
    assert "no hay skills" in sk.index()
    with pytest.raises(ValueError):
        sk.get("x")


def test_skills_index_and_get(tmp_path):
    d = tmp_path / "skills" / "acceso"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: acceso\ndescription: Pedir acceso a datos\n---\n# Acceso\n", encoding="utf-8")
    sk = Skills(tmp_path / "skills")
    assert "- acceso: Pedir acceso a datos" in sk.index()
    assert "# Acceso" in sk.get("acceso")
    with pytest.raises(ValueError):
        sk.get("../etc")


def test_service_identities_have_their_own_higher_limit(service):
    for _ in range(service.limiter.limit + 5):
        r = service.invoke("describir_tabla", {"tabla": CT}, "svc_clasificador")
        assert r.get("error", {}).get("code") != "rate_limited"
    assert service.svc_limiter.limit > service.limiter.limit


def test_approval_can_be_retried_when_apply_failed(service):
    p = service.invoke("proponer_tags", {"tabla": CT, "columna": "id_cliente", "pii": "directa",
                                        "fin_sensible": "no", "confianza": 0.9, "justificacion": "ids personales"})
    pid = p["id_propuesta"]
    assert service.decidir_propuesta(pid, True, "gob_steward")["estado"] == "aprobada_steward"
    # aplicar_tags fallo (p. ej. AccessDenied en AWS): el steward vuelve a aprobar y no queda bloqueada
    assert service.decidir_propuesta(pid, True, "gob_steward")["reintento"] is True
    assert service.invoke("aplicar_tags", {"id_propuesta": pid, "aprobado_por": "gob_steward"}) == {"estado": "aplicada"}
    with pytest.raises(StewardError) as e:
        service.decidir_propuesta(pid, True, "gob_steward")   # ya aplicada: no se reaplica
    assert e.value.code == "estado_invalido"


# ----------------------------------------------------- portal del dataset
def test_ficha_tabla_gobierno_accesos_y_uso(service):
    f = service.ficha_tabla(CT)
    assert f["tabla"] == CT and f["owner"] == "ow_riesgo" and f["gobierno"]["al_dia"] is True
    assert f["accesos"] == [] and f["uso"]["solicitudes"] == 0
    assert all(CT not in v for v in f["relacionadas"].values())

    p = service.invoke("proponer_tags", {"tabla": CT, "columna": "id_cliente", "pii": "directa",
                                        "fin_sensible": "no", "confianza": 0.7, "justificacion": "ids"})
    id_ = crear(service, True)["id_solicitud"]
    aprobar(service, id_)
    service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_riesgo"})

    f = service.ficha_tabla(CT)
    cols = {c["name"]: c for c in f["columnas"]}
    assert cols["id_cliente"]["propuesta"]["confianza"] == 0.7
    assert f["gobierno"] == {**f["gobierno"], "propuestas_abiertas": 1, "al_dia": False}
    assert [a["usuario"] for a in f["accesos"]] == ["andres"] and f["accesos"][0]["filtro_pais"] == "PA"
    assert f["uso"]["por_estado"] == {"ejecutada": 1}

    service.decidir_propuesta(p["id_propuesta"], False, "gob_steward")
    service.clock = lambda: datetime.now(UTC) + timedelta(days=200)
    f = service.ficha_tabla(CT)
    assert f["gobierno"]["al_dia"] is True and f["accesos"] == []  # vencido aunque no se haya revocado aun


def test_ficha_tabla_inexistente(service):
    with pytest.raises(StewardError):
        service.ficha_tabla("silver_x.no_existe")


def test_perfil_enmascara_todo_y_mide_el_consumo(service):
    info = {c["name"]: c for c in service.ficha_tabla(CT)["columnas"]}
    p = service.perfil_tabla(CT, "carlos")
    assert p["filas"] == 1000 and p["muestra"]
    crudos = {c: set(service.lakehouse.muestrear_columna(CT, c, 5)) for c in p["columnas"]}
    for fila in p["muestra"]:
        for c, v in fila.items():
            if info[c]["pii"] != "no" or info[c]["fin_sensible"] != "no":
                assert v == "***"
            elif any(ch.isalnum() for x in crudos[c] for ch in str(x)):
                assert v not in crudos[c] or set(v) <= set("Aa9 -:./*")
    c = service.ficha_tabla(CT)["consumo"]
    assert c["consultas"] == 1 and c["ultimas"][0]["usuario"] == "carlos" and c["bytes"] == 1000
    assert c["costo_usd"] == pytest.approx(5 * 10 / 1024**2)  # se cobra el minimo de 10 MB


def test_perfil_no_muestra_bronze_y_tiene_limite(service):
    bronze = next(t.fqn for t in service.catalog.tables() if t.capa == "bronze")
    with pytest.raises(StewardError, match="bronze"):
        service.perfil_tabla(bronze, "carlos")
    service.limiter = RateLimiter(1, 60.0)
    service.perfil_tabla(CT, "carlos")
    with pytest.raises(StewardError, match="Limite"):
        service.perfil_tabla(CT, "carlos")


def test_medir_consumo_no_tumba_la_consulta(service, monkeypatch):
    def falla(*a, **k):
        raise RuntimeError("db caida")
    monkeypatch.setattr(service.store, "audit", falla)
    assert service.perfil_tabla(CT, "carlos")["filas"] == 1000


def test_alertas_e_historial(service):
    id_ = crear(service, True)["id_solicitud"]
    assert "ow_riesgo" in service.ficha_tabla(CT)["alertas"][0]["texto"]
    aprobar(service, id_)
    service.invoke("ejecutar_grant", {"id_solicitud": id_, "aprobado_por": "ow_riesgo"})
    f = service.ficha_tabla(CT)
    assert f["alertas"] == [] and {h["quien"] for h in f["historial"]} >= {"andres"}
    exp = service.store.get_solicitud(id_)["expira_en"]
    service.clock = lambda: exp - timedelta(days=3)
    assert "vence el" in service.ficha_tabla(CT)["alertas"][0]["texto"]
    service.clock = lambda: exp + timedelta(days=1)
    assert service.ficha_tabla(CT)["alertas"][0]["nivel"] == "bad"


def test_linaje_declarado_valido_y_en_ambos_sentidos(service):
    from steward_mcp.catalog import Catalog
    from steward_mcp.config import REPO_ROOT, load_linaje

    lin = load_linaje(REPO_ROOT / "config" / "linaje.yaml")
    real = {t.fqn for t in Catalog.load(REPO_ROOT / "data" / "catalog" / "catalog.json").tables()}
    assert lin and set(lin) | {x for v in lin.values() for x in v} <= real

    def visitar(t, camino=()):
        assert t not in camino, f"ciclo en el linaje: {camino + (t,)}"
        for x in lin.get(t, []):
            visitar(x, camino + (t,))
    for t in lin:
        visitar(t)

    otra = next(t.fqn for t in service.catalog.tables() if t.fqn != CT)
    service.linaje = {CT: [otra, "no.existe"]}
    assert [x["tabla"] for x in service.ficha_tabla(CT)["linaje"]["desde"]] == [otra]
    assert [x["tabla"] for x in service.ficha_tabla(otra)["linaje"]["hacia"]] == [CT]
