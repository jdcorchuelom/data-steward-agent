"""End to end over real Streamable HTTP with the official MCP client (fake backend, in-process uvicorn)."""
from __future__ import annotations

import asyncio
import json
import socket
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from steward_mcp.server import create_app

TOKEN = "test-token"
CT = "silver_credito.cuentas_tarjeta"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
async def server(settings, service, tmp_path):
    skill = tmp_path / "skills" / "acceso"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: acceso\ndescription: Pedir acceso\n---\n# Acceso\n", encoding="utf-8")
    settings.skills_dir = tmp_path / "skills"
    settings.port = free_port()
    _mcp, app = create_app(settings, service)
    cfg = uvicorn.Config(app, host="127.0.0.1", port=settings.port, log_level="warning")
    srv = uvicorn.Server(cfg)
    task = asyncio.create_task(srv.serve())
    for _ in range(100):
        if srv.started:
            break
        await asyncio.sleep(0.05)
    yield f"http://127.0.0.1:{settings.port}", service
    srv.should_exit = True
    await task


@asynccontextmanager
async def mcp_session(base):
    async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            yield s


async def call(s, name, **args):
    res = await s.call_tool(name, args)
    assert not res.isError, res
    return json.loads(res.content[0].text)


async def test_health_and_auth(server):
    base, _ = server
    async with httpx.AsyncClient() as c:
        assert (await c.get(f"{base}/healthz")).json()["ok"] is True
        r = await c.post(f"{base}/mcp", json={})
        assert r.status_code == 401
        r = await c.post(f"{base}/admin/revocar-vencidos")
        assert r.status_code == 401
        r = await c.post(f"{base}/admin/revocar-vencidos", headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200 and r.json() == {"revocadas": [], "errores": []}


async def test_lists_nine_tools_and_skill_resources(server):
    base, _ = server
    async with mcp_session(base) as s:
        names = {t.name for t in (await s.list_tools()).tools}
        assert names == {"buscar_datasets", "describir_tabla", "muestrear_columna", "permisos_actuales",
                         "verificar_acceso", "crear_solicitud", "proponer_tags", "ejecutar_grant", "aplicar_tags"}
        tools = {t.name: t for t in (await s.list_tools()).tools}
        assert "confirmado=false" in tools["crear_solicitud"].description
        idx = await s.read_resource("skill://index")
        assert "acceso" in idx.contents[0].text
        sk = await s.read_resource("skill://acceso")
        assert "# Acceso" in sk.contents[0].text


async def test_full_flow_request_approve_execute_verify(server):
    base, svc = server
    async with mcp_session(base) as s:
        found = await call(s, "buscar_datasets", texto="cuentas de tarjeta de credito", limite=3)
        assert any(r["tabla"] == CT for r in found["resultados"])

        before = await call(s, "verificar_acceso", usuario="andres", tabla=CT)
        assert before["permitido"] is False

        args = dict(usuario="andres", tablas=[CT], plazo_dias=180, proposito="modelo de mora")
        prev = await call(s, "crear_solicitud", confirmado=False, **args)
        assert prev["estado"] == "requiere_confirmacion"
        sol = await call(s, "crear_solicitud", confirmado=True, **args)
        assert sol["estado"] == "pendiente_owner" and sol["owner"] == "ow_riesgo"
        id_ = sol["id_solicitud"]

        # not yet approved: execution must fail
        assert (await call(s, "ejecutar_grant", id_solicitud=id_, aprobado_por="ow_riesgo"))["error"]["code"] == "estado_invalido"

        # simulated owner approval in the store (the inbox does this in production)
        svc.store.update_solicitud(id_, estado="aprobada", aprobado_por="ow_riesgo")
        done = await call(s, "ejecutar_grant", id_solicitud=id_, aprobado_por="ow_riesgo")
        assert done["estado"] == "ejecutada" and done["filtro_creado"]

        v = await call(s, "verificar_acceso", usuario="andres", tabla=CT)
        assert v["permitido"] is True
        assert v["paises_visibles"] == ["PA"]
        assert "pan_token" not in v["columnas_visibles"]
        assert v["filas_muestra"] == 5 and all(r["pais_iso"] == "PA" for r in v["muestra"])
        assert all("pan_token" not in r for r in v["muestra"])

        perms = await call(s, "permisos_actuales", usuario="andres")
        assert perms["permisos"][0]["id_solicitud"] == id_

        # another user still has nothing
        assert (await call(s, "verificar_acceso", usuario="sofia", tabla=CT))["permitido"] is False


async def test_error_shape_over_wire(server):
    base, _ = server
    async with mcp_session(base) as s:
        r = await call(s, "describir_tabla", tabla="silver_credito.nada")
        assert r == {"error": {"code": "tabla_no_existe", "mensaje": r["error"]["mensaje"]}}


async def test_admin_endpoints(server):
    base, svc = server
    h = {"Authorization": f"Bearer {TOKEN}"}
    async with mcp_session(base) as s:
        sol = await call(s, "crear_solicitud", usuario="andres", tablas=["gold_riesgo.cartera_mensual_pa"],
                         plazo_dias=30, confirmado=True)
    async with httpx.AsyncClient() as c:
        lst = (await c.get(f"{base}/admin/solicitudes", params={"owner": "ow_riesgo_pa"}, headers=h)).json()
        assert [x["id"] for x in lst["solicitudes"]] == [sol["id_solicitud"]]
        bad = await c.post(f"{base}/admin/decidir-solicitud", headers=h,
                           json={"id_solicitud": sol["id_solicitud"], "aprobar": True, "aprobado_por": "ow_pagos"})
        assert bad.status_code == 400
        ok = await c.post(f"{base}/admin/decidir-solicitud", headers=h,
                          json={"id_solicitud": sol["id_solicitud"], "aprobar": True, "aprobado_por": "ow_riesgo_pa"})
        assert ok.json() == {"estado": "aprobada"}
    async with mcp_session(base) as s:
        done = await call(s, "ejecutar_grant", id_solicitud=sol["id_solicitud"], aprobado_por="ow_riesgo_pa")
        assert done["estado"] == "ejecutada"
