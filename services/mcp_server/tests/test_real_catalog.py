"""Sanity checks against the generated data/catalog/catalog.json (skipped if it does not exist yet)."""
from __future__ import annotations

import pytest

from steward_mcp.catalog import Catalog
from steward_mcp.config import REPO_ROOT
from steward_mcp.policy import Solicitud

PATH = REPO_ROOT / "data" / "catalog" / "catalog.json"
pytestmark = pytest.mark.skipif(not PATH.exists(), reason="catalog.json not generated yet")


@pytest.fixture(scope="module")
def real():
    return Catalog.load(PATH)


def test_every_multi_table_has_pais_iso(real):
    for t in real.tables():
        if t.pais == "multi":
            assert t.column("pais_iso"), t.fqn


def test_trap_columns_exist(real):
    names = {c["name"] for t in real.tables() for c in t.columns}
    for n in ["tel_tienda", "observaciones", "cedula_cliente", "curp", "nif", "cod_postal",
              "ruc_comercio", "cuenta_liquidacion", "pan_token"]:
        assert n in names, n


def test_policy_on_real_catalog(engine, real, users):
    d = engine.evaluar(Solicitud("andres", ["silver_credito.cuentas_tarjeta"], plazo_dias=180,
                                 proposito="modelo de mora"), users["andres"], real)
    assert d.estado == "pendiente_owner" and d.ajustes["filtro_pais"] == "PA"
    assert "pan_token" in d.ajustes["columnas_excluidas"] and d.ajustes["plazo_dias"] == 90
    d = engine.evaluar(Solicitud("valeria", ["gold_riesgo.cartera_mensual_pa"], plazo_dias=30), users["valeria"], real)
    assert d.regla_id == "R09"
    d = engine.evaluar(Solicitud("andres", ["bronze_credito.buro_crudo"], plazo_dias=30, filtro_pais="PA"),
                       users["andres"], real)
    assert d.regla_id == "R01"


def test_fake_backend_samples_for_every_trap_column(real):
    from steward_mcp.backends.fake import FakeLakehouse

    lh = FakeLakehouse(real)
    t = real.get("silver_clientes.clientes")
    for c in t.columns:
        vals = lh.muestrear_columna(t.fqn, c["name"], 50)
        assert len(vals) == 50
