from __future__ import annotations

import copy

import pytest

from steward_mcp.config import REPO_ROOT, Settings
from steward_mcp.policy import PolicyEngine, Solicitud, evaluar


def texto(policy, rid):
    return next(r["texto"] for r in policy["reglas"] if r["id"] == rid)


def sol(usuario, tablas, **kw):
    kw.setdefault("plazo_dias", 30)
    return Solicitud(usuario=usuario, tablas=tablas, **kw)


def test_r01_bronze_blocked(engine, catalog, users, policy):
    d = engine.evaluar(sol("andres", ["bronze_core.transacciones_raw"], filtro_pais="PA", proposito="analisis"),
                       users["andres"], catalog)
    assert d.estado == "rechazada"
    assert d.regla_citada == {"id": "R01", "texto": texto(policy, "R01")}


def test_r02_multi_without_country_filter_is_forced(engine, catalog, users):
    d = engine.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"], proposito="modelo de mora"),
                       users["andres"], catalog)
    assert d.estado == "pendiente_owner"
    assert d.ajustes["filtro_pais"] == "PA"
    assert "R02" in [r["id"] for r in d.ajustes["reglas_aplicadas"]]


def test_r02_regional_user_must_choose_country(catalog, engine):
    perfil = {"id": "x", "rol": "auditor", "area": "auditoria", "paises": ["CO", "PE"], "capacitaciones": []}
    d = engine.evaluar(sol("x", ["silver_credito.cuentas_tarjeta"], proposito="auditoria anual"), perfil, catalog)
    assert d.estado == "rechazada" and d.regla_id == "R02"
    d2 = engine.evaluar(sol("x", ["silver_credito.cuentas_tarjeta"], filtro_pais="PE", proposito="auditoria anual"),
                        perfil, catalog)
    assert d2.estado == "pendiente_owner" and d2.ajustes["filtro_pais"] == "PE"


def test_r03_restricted_columns_excluded(engine, catalog, users):
    d = engine.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"], proposito="modelo de mora"),
                       users["andres"], catalog)
    assert "pan_token" in d.ajustes["columnas_excluidas"]
    assert "R03" in [r["id"] for r in d.ajustes["reglas_aplicadas"]]
    d2 = engine.evaluar(sol("sofia", ["silver_pagos.comercios"], proposito="deteccion de fraude"),
                        users["sofia"], catalog)
    assert "cuenta_liquidacion" in d2.ajustes["columnas_excluidas"]
    assert "cedula_representante" not in d2.ajustes["columnas_excluidas"]  # PII directa is not auto-excluded


def test_r03_user_exclusions_are_merged(engine, catalog, users):
    d = engine.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"], proposito="modelo de mora",
                           columnas_excluidas=["saldo"]), users["andres"], catalog)
    assert set(d.ajustes["columnas_excluidas"]) == {"pan_token", "saldo"}


def test_r04_plazo_reduced_with_pii(engine, catalog, users):
    d = engine.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"], plazo_dias=180, proposito="modelo de mora"),
                       users["andres"], catalog)
    assert d.estado == "pendiente_owner"
    assert d.ajustes["plazo_dias"] == 90
    assert "R04" in [r["id"] for r in d.ajustes["reglas_aplicadas"]]


def test_r04_no_pii_keeps_365(engine, catalog, users):
    d = engine.evaluar(sol("andres", ["gold_riesgo.cartera_mensual_pa"], plazo_dias=300), users["andres"], catalog)
    assert d.estado == "pendiente_owner" and d.ajustes["plazo_dias"] == 300
    assert d.ajustes["sensible"] is False


def test_r05_purpose_required_with_sensitive_data(engine, catalog, users, policy):
    d = engine.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"]), users["andres"], catalog)
    assert d.estado == "rechazada"
    assert d.regla_citada["id"] == "R05"
    assert d.regla_citada["texto"] == texto(policy, "R05")
    assert d.ajustes["accion_sugerida"] == "pedir_proposito"
    d2 = engine.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"], proposito="n/a"), users["andres"], catalog)
    assert d2.regla_id == "R05"  # a non-answer is not a purpose


def test_r05_not_needed_without_sensitive_data(engine, catalog, users):
    d = engine.evaluar(sol("andres", ["gold_riesgo.cartera_mensual_pa"]), users["andres"], catalog)
    assert d.estado == "pendiente_owner"


def test_r05_restricted_excluded_column_does_not_count(engine, catalog, users):
    # Only fin_sensible=restringido + nothing else sensitive: excluded column alone does not trigger R05.
    d = engine.evaluar(
        sol("andres", ["silver_credito.cuentas_tarjeta"], columnas_excluidas=["id_cliente", "limite_credito", "saldo"]),
        users["andres"], catalog)
    assert d.estado == "pendiente_owner"
    assert d.ajustes["sensible"] is False


def test_r06_owner_always_required(engine, catalog, users, policy):
    d = engine.evaluar(sol("andres", ["gold_riesgo.cartera_mensual_pa"]), users["andres"], catalog)
    assert d.estado == "pendiente_owner"
    assert d.regla_citada == {"id": "R06", "texto": texto(policy, "R06")}
    assert d.ajustes["owner"] == "ow_riesgo_pa" and d.ajustes["requiere_owner"] is True


def test_r07_lucia_spain_pii_rejected(engine, catalog, users, policy):
    d = engine.evaluar(sol("lucia", ["silver_clientes.clientes_es"], proposito="campana"), users["lucia"], catalog)
    assert d.estado == "rechazada"
    assert d.regla_citada == {"id": "R07", "texto": texto(policy, "R07")}


def test_r07_multi_table_with_es_filter(engine, catalog, users):
    d = engine.evaluar(sol("lucia", ["silver_clientes.clientes"], filtro_pais="ES", proposito="campana"),
                       users["lucia"], catalog)
    assert d.estado == "rechazada" and d.regla_id == "R07"


def test_r07_passes_with_training(engine, catalog, users):
    perfil = {**users["carlos"], "paises": ["ES"], "capacitaciones": ["rgpd"]}
    d = engine.evaluar(sol("carlos", ["silver_clientes.clientes_es"], proposito="conciliacion"), perfil, catalog)
    assert d.estado == "pendiente_owner"


def test_r07_passes_when_pii_columns_excluded(engine, catalog, users):
    d = engine.evaluar(sol("lucia", ["silver_clientes.clientes_es"], columnas_excluidas=["nif", "email"]),
                       users["lucia"], catalog)
    # lucia is marketing too (R08), but no PII columns remain so nothing blocks
    assert d.estado == "pendiente_owner"


def test_r08_marketing_cannot_get_direct_pii(engine, catalog, users, policy):
    perfil = {**users["lucia"], "paises": ["MX"]}
    d = engine.evaluar(sol("lucia", ["silver_clientes.clientes"], filtro_pais="MX", proposito="segmentacion"),
                       perfil, catalog)
    assert d.estado == "rechazada"
    assert d.regla_citada == {"id": "R08", "texto": texto(policy, "R08")}
    assert "curp" in d.ajustes["columnas_pii"]


def test_r08_marketing_ok_when_direct_pii_excluded(engine, catalog, users):
    perfil = {**users["lucia"], "paises": ["MX"]}
    directas = ["doc_identidad", "cedula_cliente", "curp", "nombre", "observaciones"]
    d = engine.evaluar(
        sol("lucia", ["silver_clientes.clientes"], filtro_pais="MX", proposito="segmentacion",
            columnas_excluidas=directas), perfil, catalog)
    assert d.estado == "pendiente_owner"  # indirecta (cod_postal) is allowed for marketing


def test_r09_valeria_cannot_ask_panama_table(engine, catalog, users, policy):
    d = engine.evaluar(sol("valeria", ["gold_riesgo.cartera_mensual_pa"]), users["valeria"], catalog)
    assert d.estado == "rechazada"
    assert d.regla_citada == {"id": "R09", "texto": texto(policy, "R09")}


def test_r09_valeria_cannot_filter_other_country(engine, catalog, users):
    d = engine.evaluar(sol("valeria", ["silver_credito.cuentas_tarjeta"], filtro_pais="PA", proposito="comparativo"),
                       users["valeria"], catalog)
    assert d.estado == "rechazada" and d.regla_id == "R09"


def test_r09_regional_role_exempt(engine, catalog, users):
    perfil = {**users["valeria"], "rol": "auditor"}
    d = engine.evaluar(sol("valeria", ["gold_riesgo.cartera_mensual_pa"]), perfil, catalog)
    assert d.estado == "pendiente_owner"


def test_own_country_ok(engine, catalog, users):
    d = engine.evaluar(sol("valeria", ["silver_ventas.ventas_pe"], plazo_dias=365), users["valeria"], catalog)
    assert d.estado == "pendiente_owner" and d.ajustes["plazo_dias"] == 365


def test_precedence_bronze_before_country(engine, catalog, users):
    d = engine.evaluar(sol("valeria", ["bronze_core.transacciones_raw"], filtro_pais="PA"), users["valeria"], catalog)
    assert d.regla_id == "R01"


def test_rules_are_read_from_yaml_not_hardcoded(policy, catalog, users):
    p = copy.deepcopy(policy)
    p["plazo_max_dias"]["con_pii_o_fin"] = 30
    for r in p["reglas"]:
        if r["id"] == "R05":
            r["texto"] = "TEXTO NUEVO R05"
    eng = PolicyEngine(p)
    d = eng.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"], plazo_dias=60, proposito="modelo de mora"),
                    users["andres"], catalog)
    assert d.ajustes["plazo_dias"] == 30
    d2 = eng.evaluar(sol("andres", ["silver_credito.cuentas_tarjeta"]), users["andres"], catalog)
    assert d2.regla_citada["texto"] == "TEXTO NUEVO R05"


def test_module_level_evaluar_loads_yaml(catalog, users, monkeypatch):
    monkeypatch.setenv("POLICY_PATH", str(REPO_ROOT / "config" / "policy.yaml"))
    d = evaluar({"usuario": "andres", "tablas": ["gold_riesgo.cartera_mensual_pa"], "plazo_dias": 10},
                users["andres"], catalog)
    assert d.estado == "pendiente_owner"
    assert isinstance(Settings.from_env().policy_path, type(REPO_ROOT))


def test_unknown_table_raises(engine, catalog, users):
    from steward_mcp.errors import StewardError

    with pytest.raises(StewardError):
        engine.evaluar(sol("andres", ["x.y"]), users["andres"], catalog)
