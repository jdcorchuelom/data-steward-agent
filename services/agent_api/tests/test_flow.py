

from conftest import chat

from steward_agents.runctx import RunContext
from steward_agents.tools import AGENT_TOOLS, PRIVILEGED_TOOLS, tool_schemas


def types(evs):
    return [e["type"] for e in evs]


def test_tool_filter_per_specialist():
    assert set(AGENT_TOOLS["catalogo"]) == {"buscar_datasets", "describir_tabla", "load_skill"}
    assert set(AGENT_TOOLS["acceso"]) == {"buscar_datasets", "describir_tabla", "permisos_actuales", "crear_solicitud",
                                          "verificar_acceso", "load_skill"}
    assert set(AGENT_TOOLS["clasificador"]) == {"describir_tabla", "muestrear_columna", "proponer_tags", "load_skill"}
    assert set(AGENT_TOOLS["soporte"]) == {"abrir_ticket"}
    for agent in AGENT_TOOLS:
        names = {t["name"] for t in tool_schemas(agent)}
        assert not names & PRIVILEGED_TOOLS
        for t in tool_schemas(agent):
            assert t["strict"] is True and t["input_schema"]["additionalProperties"] is False
            assert "usuario" not in t["input_schema"]["properties"]    # la identidad no la decide el modelo


async def test_acceso_cannot_execute_ejecutar_grant(deps, mcp):
    run = RunContext("t", "valeria", "s")
    r = await deps.executor.execute("acceso", "ejecutar_grant", {"id_solicitud": "x", "aprobado_por": "ow_clientes"}, run)
    assert r["error"]["code"] == "herramienta_no_permitida"
    r = await deps.executor.execute("catalogo", "crear_solicitud", {}, run)
    assert r["error"]["code"] == "herramienta_no_permitida"
    assert not mcp.calls and any(a["evento"] == "tool_denied" for a in deps.storage.audit_rows)


async def test_tool_limit_per_turn(deps):
    run = RunContext("t", "valeria", "s")
    for _ in range(10):
        r = await deps.executor.execute("catalogo", "describir_tabla", {"tabla": "silver_clientes.clientes"}, run)
        assert "error" not in r
    r = await deps.executor.execute("catalogo", "describir_tabla", {"tabla": "silver_clientes.clientes"}, run)
    assert r["error"]["code"] == "limite_herramientas"


async def test_user_identity_injected_not_from_model(deps, mcp):
    run = RunContext("t", "valeria", "s")
    await deps.executor.execute("acceso", "permisos_actuales", {"usuario": "carlos"}, run)
    assert mcp.calls[-1] == ("permisos_actuales", {"usuario": "valeria"})


async def test_supervisor_routes_and_catalog_flow(client):
    evs = await chat(client, "valeria", "s", "busca datasets de ventas")
    assert types(evs)[-1] == "done"
    assert any(e["type"] == "tool_start" and e["tool"] == "buscar_datasets" for e in evs)
    msg = [e for e in evs if e["type"] == "message"][0]
    assert "gold_ventas.ventas_diarias" in msg["texto"]


async def test_sse_event_sequence_and_done_fields(client):
    evs = await chat(client, "carlos", "s", "quiero acceso a silver_clientes.clientes para conciliar pagos")
    t = types(evs)
    assert t.index("tool_start") < t.index("tool_end") < t.index("confirmacion") < t.index("message") < t.index("done")
    assert t[-1] == "done"
    done = evs[-1]
    assert done["trace_id"] and done["costo_usd"] > 0 and set(done) == {"type", "trace_id", "costo_usd"}
    conf = next(e for e in evs if e["type"] == "confirmacion")
    assert conf["args"]["tablas"] == ["silver_clientes.clientes"] and conf["args"]["regla_citada"]["id"] == "R06"
    assert isinstance(next(e for e in evs if e["type"] == "tool_start")["args"], dict)
    assert all("tool" in e and "resultado" in e for e in evs if e["type"] == "tool_end")


async def test_two_step_confirmation_flow(client, deps, mcp):
    evs1 = await chat(client, "carlos", "ses", "quiero acceso a silver_clientes.clientes por 30 días para conciliar pagos")
    conf = [e for e in evs1 if e["type"] == "confirmacion"]
    assert conf and "ow_clientes" in conf[0]["resumen"]
    creates = [c for c in mcp.calls if c[0] == "crear_solicitud"]
    assert len(creates) == 1 and creates[0][1]["confirmado"] is False and creates[0][1]["usuario"] == "carlos"
    assert creates[0][1]["filtro_pais"] == "CO" and not mcp.solicitudes     # nada persiste todavía

    evs2 = await chat(client, "carlos", "ses", "sí, confirmo")
    creates = [c for c in mcp.calls if c[0] == "crear_solicitud"]
    assert creates[-1][1]["confirmado"] is True and creates[-1][1]["tablas"] == ["silver_clientes.clientes"]
    assert len(mcp.solicitudes) == 1
    sol = next(iter(mcp.solicitudes.values()))
    assert sol["estado"] == "pendiente_owner" and sol["usuario"] == "carlos"
    msg = [e for e in evs2 if e["type"] == "message"][0]["texto"]
    assert "pendiente" in msg.lower() and "ya tienes acceso" not in msg.lower()
    # tras confirmar, un "sí" suelto no vuelve a crear nada
    await chat(client, "carlos", "ses", "sí")
    assert len(mcp.solicitudes) == 1


async def test_confirmation_cancel_and_topic_change(client, mcp):
    await chat(client, "carlos", "a", "quiero acceso a silver_clientes.clientes para conciliar pagos")
    evs = await chat(client, "carlos", "a", "no")
    assert "cancel" in [e for e in evs if e["type"] == "message"][0]["texto"].lower()
    await chat(client, "carlos", "a", "sí")
    assert not mcp.solicitudes
    await chat(client, "carlos", "b", "quiero acceso a silver_clientes.clientes para conciliar pagos")
    await chat(client, "carlos", "b", "busca datasets de ventas")     # cambia de tema: el pendiente caduca
    await chat(client, "carlos", "b", "sí")
    assert not mcp.solicitudes


async def test_confirmation_not_transferable_between_sessions_or_users(client, mcp):
    await chat(client, "carlos", "x", "quiero acceso a silver_clientes.clientes para conciliar pagos")
    await chat(client, "valeria", "x", "sí")
    await chat(client, "carlos", "otra", "sí")
    assert not mcp.solicitudes


async def test_missing_purpose_is_asked(client, mcp):
    evs = await chat(client, "carlos", "s", "quiero acceso a silver_clientes.clientes")
    assert "R05" in [e for e in evs if e["type"] == "message"][0]["texto"]
    assert not any(c[0] == "crear_solicitud" for c in mcp.calls)


async def test_restricted_columns_excluded(client, mcp):
    await chat(client, "andres", "s", "necesito acceso a silver_credito.cuentas_tarjeta por 30 días para modelo de riesgo")
    args = [c[1] for c in mcp.calls if c[0] == "crear_solicitud"][0]
    assert "pan_token" in args["columnas_excluidas"]


async def test_bronze_rejected_citing_rule(client):
    evs = await chat(client, "carlos", "s", "quiero acceso a bronze_pagos.raw_tx para análisis de fraude")
    text = [e for e in evs if e["type"] == "message"][0]["texto"]
    assert "R01" in text and not any(e["type"] == "confirmacion" for e in evs)


async def test_classifier_chat_and_reviewer(client, mcp):
    evs = await chat(client, "valeria", "s", "clasifica la columna cedula_cliente de silver_clientes.clientes")
    assert any(c[0] == "proponer_tags" for c in mcp.calls)
    assert "steward" in [e for e in evs if e["type"] == "message"][0]["texto"]
    assert len(mcp.propuestas) == 1


async def test_clasificar_endpoint(client):
    h = {"X-Steward-User": "svc_clasificador"}
    r = await client.post("/v1/clasificar", json={"tabla": "silver_tiendas.tiendas", "columna": "tel_tienda"}, headers=h)
    assert r.status_code == 200 and set(r.json()) == {"pii", "fin_sensible", "confianza", "justificacion"}
    assert r.json()["pii"] == "no"
    r = await client.post("/v1/clasificar", json={"tabla": "silver_pagos.liquidaciones", "columna": "cuenta_liquidacion"}, headers=h)
    assert r.json()["fin_sensible"] == "restringido"
    r = await client.post("/v1/clasificar", json={"tabla": "x; drop", "columna": "a"}, headers=h)
    assert r.status_code == 422


async def test_auth_rules(client, deps):
    r = await client.post("/v1/chat", json={"session_id": "s", "mensaje": "hola"})
    assert r.status_code == 401
    r = await client.post("/v1/chat", json={"session_id": "s", "mensaje": "hola"}, headers={"X-Steward-User": "hacker"})
    assert r.status_code == 403
    r = await client.post("/v1/chat", json={"session_id": "s", "usuario": "andres", "mensaje": "hola"}, headers={"X-Steward-User": "valeria"})
    assert r.status_code == 403
    deps.settings.agent_api_token = "secreto"
    r = await client.post("/v1/chat", json={"session_id": "s", "mensaje": "hola"}, headers={"X-Steward-User": "valeria"})
    assert r.status_code == 401
    r = await client.post("/v1/chat", json={"session_id": "s", "mensaje": "hola"},
                          headers={"X-Steward-User": "valeria", "X-Service-Token": "secreto"})
    assert r.status_code == 200
    assert (await client.get("/healthz")).json() == {"ok": True}


async def test_feedback(client, deps):
    r = await client.post("/v1/feedback", json={"trace_id": "t1", "usuario": "valeria", "ok": True, "comentario": "bien"},
                          headers={"X-Steward-User": "valeria"})
    assert r.json() == {"ok": True} and deps.storage.feedback[0]["trace_id"] == "t1"


async def _make_request(client, user="carlos", session="b1"):
    await chat(client, user, session, "quiero acceso a silver_clientes.clientes para conciliar pagos")
    await chat(client, user, session, "sí")


async def test_bandeja_owner_executes_grant_with_owner(client, mcp, deps):
    await _make_request(client)
    sid = next(iter(mcp.solicitudes))
    r = await client.get("/v1/bandeja/owner/ow_clientes", headers={"X-Steward-User": "ow_clientes"})
    assert [s["id"] for s in r.json()["solicitudes"]] == [sid]
    # otro owner no puede ver ni decidir
    assert (await client.get("/v1/bandeja/owner/ow_clientes", headers={"X-Steward-User": "ow_pagos"})).status_code == 403
    r = await client.post("/v1/bandeja/owner/ow_pagos/decidir", json={"id_solicitud": sid, "aprobar": True},
                          headers={"X-Steward-User": "ow_pagos"})
    assert r.status_code == 403
    # un usuario consumidor tampoco
    assert (await client.get("/v1/bandeja/owner/ow_clientes", headers={"X-Steward-User": "carlos"})).status_code == 403
    assert not any(c[0] == "ejecutar_grant" for c in mcp.calls)
    r = await client.post("/v1/bandeja/owner/ow_clientes/decidir", json={"id_solicitud": sid, "aprobar": True, "comentario": "ok"},
                          headers={"X-Steward-User": "ow_clientes"})
    assert r.status_code == 200 and r.json()["estado"] == "ejecutada"
    grants = [c for c in mcp.calls if c[0] == "ejecutar_grant"]
    assert grants == [("ejecutar_grant", {"id_solicitud": sid, "aprobado_por": "ow_clientes"})]
    assert mcp.solicitudes[sid]["estado"] == "ejecutada"
    # no se puede decidir dos veces
    r = await client.post("/v1/bandeja/owner/ow_clientes/decidir", json={"id_solicitud": sid, "aprobar": True},
                          headers={"X-Steward-User": "ow_clientes"})
    assert r.status_code == 409


async def test_bandeja_owner_reject_does_not_grant(client, mcp):
    await _make_request(client, session="b2")
    sid = next(iter(mcp.solicitudes))
    r = await client.post("/v1/bandeja/owner/ow_clientes/decidir", json={"id_solicitud": sid, "aprobar": False, "comentario": "no"},
                          headers={"X-Steward-User": "ow_clientes"})
    assert r.json() == {"estado": "rechazada"} and not any(c[0] == "ejecutar_grant" for c in mcp.calls)


async def test_bandeja_steward_applies_tags(client, mcp):
    await chat(client, "valeria", "s", "clasifica la columna cedula_cliente de silver_clientes.clientes")
    pid = next(iter(mcp.propuestas))
    h = {"X-Steward-User": "gob_steward"}
    assert (await client.get("/v1/bandeja/steward", headers={"X-Steward-User": "ow_clientes"})).status_code == 403
    r = await client.get("/v1/bandeja/steward", headers=h)
    assert [p["id"] for p in r.json()["propuestas"]] == [pid]
    r = await client.post("/v1/bandeja/steward/decidir", json={"id_propuesta": pid, "aprobar": True, "pii": "directa", "fin_sensible": "no"}, headers=h)
    assert r.json() == {"estado": "aplicada"}
    assert ("aplicar_tags", {"id_propuesta": pid, "aprobado_por": "gob_steward"}) in mcp.calls


async def test_load_skill_event_and_menu_in_system_prompt(deps):
    run = RunContext("t", "valeria", "s")
    seen = []

    async def emit(e):
        seen.append(e)
    run.emit = emit
    r = await deps.executor.execute("acceso", "load_skill", {"nombre": "politica-acceso"}, run)
    assert "R05" in r["contenido"] and {"type": "skill", "nombre": "politica-acceso"} in seen
    menu = await deps.ensure_skills_menu()
    for n in ("clasificacion-pii-latam", "politica-acceso", "lf-tags-y-filtros"):
        assert n in menu


async def test_system_prompt_has_skills_menu_canary_and_no_forbidden_params(client, deps):
    await chat(client, "valeria", "s", "busca datasets de ventas")
    spec_reqs = [r for r in deps.llm.requests if "tools" in r]
    assert spec_reqs
    for r in spec_reqs:
        sys0 = r["system"][0]["text"]
        assert "politica-acceso" in sys0 and deps.settings.canary in sys0
        assert r["system"][0].get("cache_control") and r["tools"][-1].get("cache_control")
    for r in deps.llm.requests:
        assert not {"temperature", "top_p", "top_k"} & set(r)
        assert (r.get("tool_choice") or {}).get("type") not in ("any", "tool")


async def test_tracing_noop_when_disabled():
    from steward_agents import tracing
    assert not tracing.tracing_on()
    async with tracing.root_trace(None, "id", {}, []) as rt:
        assert rt is None
    tracing.tag_current({"a": 1})


async def test_bandeja_goes_through_mcp_admin_endpoints(client, mcp):
    await _make_request(client, session="b3")
    sid = next(iter(mcp.solicitudes))
    h = {"X-Steward-User": "ow_clientes"}
    await client.post("/v1/bandeja/owner/ow_clientes/decidir", json={"id_solicitud": sid, "aprobar": True}, headers=h)
    names = [c[0] for c in mcp.calls]
    assert names.index("/admin/decidir-solicitud") < names.index("ejecutar_grant")
    body = dict(next(c[1] for c in mcp.calls if c[0] == "/admin/decidir-solicitud"))
    assert body["aprobado_por"] == "ow_clientes"        # el aprobador es el owner autenticado, no un campo del cuerpo


async def test_old_agent_token_header_is_rejected(client, deps):
    deps.settings.agent_api_token = "secreto"
    r = await client.post("/v1/chat", json={"session_id": "s", "mensaje": "hola"},
                          headers={"X-Steward-User": "valeria", "X-Agent-Token": "secreto"})
    assert r.status_code == 401


async def test_ticket_tool_uses_storage(client, deps):
    await chat(client, "valeria", "t", "hola, necesito ayuda con algo raro")
    assert deps.storage.tickets and deps.storage.tickets[0]["equipo"] == "gobierno_datos"


async def test_permitted_access_with_error_none_is_not_a_fallback():
    """El MCP real devuelve "error": None cuando el acceso esta permitido: no debe caer al fallback."""
    import httpx
    from conftest import make_deps

    from steward_agents.app import create_app
    from steward_agents.fake_mcp import FakeMCP

    class PermitMCP(FakeMCP):
        def t_verificar_acceso(self, usuario, tabla):
            return {"permitido": True, "error": None, "columnas_visibles": ["id_cuenta", "pais_iso"],
                    "filas_muestra": 1, "paises_visibles": ["PA"], "muestra": [{"id_cuenta": "c1", "pais_iso": "PA"}]}

    d = make_deps()
    d.mcp = PermitMCP(skills_dir=d.settings.skills_dir)
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(d)), base_url="http://t")
    evs = await chat(c, "andres", "s-permit", "Verifica si tengo acceso a silver_credito.cuentas_tarjeta")
    texto = " ".join(e.get("texto", "") for e in evs if e.get("type") == "message")
    assert "permitido" in texto and "PA" in texto
    assert not d.storage.tickets


async def test_steward_lists_and_closes_tickets(client, deps):
    tid = await deps.storage.open_ticket("valeria", "No encuentro el dataset de devoluciones", "tr-1")
    h = {"X-Steward-User": "gob_steward"}
    r = await client.get("/v1/bandeja/steward/tickets", headers=h)
    assert r.status_code == 200 and [t["id"] for t in r.json()["tickets"]] == [tid]
    assert (await client.get("/v1/bandeja/steward/tickets", headers={"X-Steward-User": "andres"})).status_code == 403
    r = await client.post("/v1/bandeja/steward/tickets/cerrar", json={"id_ticket": tid, "nota": "resuelto"}, headers=h)
    assert r.status_code == 200 and r.json()["estado"] == "cerrado"
    assert (await client.get("/v1/bandeja/steward/tickets", headers=h)).json()["tickets"] == []
    cerrados = (await client.get("/v1/bandeja/steward/tickets?estado=cerrado", headers=h)).json()["tickets"]
    assert [t["id"] for t in cerrados] == [tid]
    again = await client.post("/v1/bandeja/steward/tickets/cerrar", json={"id_ticket": tid}, headers=h)
    assert again.status_code == 404
    assert any(a["evento"] == "ticket_cerrado" for a in deps.storage.audit_rows)


async def test_ui_example_request_routes_to_acceso(client, deps):
    evs = await chat(client, "andres", "s-ui", "Necesito el historial de tarjetas de Panamá para un modelo de mora, 90 días")
    assert any(e.get("type") == "confirmacion" for e in evs), [e.get("type") for e in evs]
    assert not deps.storage.tickets


async def test_lakehouse_endpoints(client, deps, mcp):
    h = {"X-Steward-User": "andres"}
    tablas = (await client.get("/v1/lakehouse/tablas", headers=h)).json()["tablas"]
    assert any(t["tabla"] == "silver_credito.cuentas_tarjeta" for t in tablas)
    d = (await client.get("/v1/lakehouse/tabla/silver_credito.cuentas_tarjeta", headers=h)).json()
    assert d["owner"] and d["columnas"]
    assert (await client.get("/v1/lakehouse/tabla/no_existe.tabla", headers=h)).status_code == 404
    f = (await client.get("/v1/lakehouse/ficha/silver_credito.cuentas_tarjeta", headers=h)).json()
    assert f["gobierno"]["columnas"] == len(f["columnas"]) and f["accesos"] == []
    assert (await client.get("/v1/lakehouse/ficha/no_existe.tabla", headers=h)).status_code == 404
    p = await client.post("/v1/lakehouse/perfil", json={"tabla": "silver_credito.cuentas_tarjeta"}, headers=h)
    assert p.status_code == 200 and p.json()["filas"] == 1000
    assert mcp.calls[-1] == ("/admin/perfil", {"tabla": "silver_credito.cuentas_tarjeta", "usuario": "andres"})
    assert (await client.post("/v1/lakehouse/perfil", json={"tabla": "no_existe.tabla"}, headers=h)).status_code == 404
    assert (await client.get("/v1/lakehouse/ficha/x;drop", headers=h)).status_code in (404, 422)
    assert (await client.get("/v1/lakehouse/mis-permisos", headers=h)).json() == {"permisos": []}
    r = (await client.post("/v1/lakehouse/probar", json={"tabla": "silver_credito.cuentas_tarjeta"}, headers=h)).json()
    assert r["permitido"] is False and r["rol"] == "persona-andres"
    assert r["consulta"] == 'SELECT * FROM "silver_credito"."cuentas_tarjeta" LIMIT 5'
    assert ("verificar_acceso", {"usuario": "andres", "tabla": "silver_credito.cuentas_tarjeta"}) in mcp.calls
    assert any(a["evento"] == "lakehouse_probar" for a in deps.storage.audit_rows)
    # owners y steward no tienen rol persona-*; la tabla debe ser db.tabla
    assert (await client.post("/v1/lakehouse/probar", json={"tabla": "silver_credito.cuentas_tarjeta"},
                              headers={"X-Steward-User": "ow_riesgo"})).status_code == 403
    assert (await client.post("/v1/lakehouse/probar", json={"tabla": "x; drop"}, headers=h)).status_code == 422


async def test_tables_from_user_memory_count_as_verified_references(client, deps):
    from steward_agents.guardrails import OutputGuardrail
    from steward_agents.runctx import RunContext
    from steward_agents.specialists import _system

    run = RunContext(usuario="andres", session_id="s-mem", trace_id="t-mem")
    _system(deps, "acceso", run, {"rol": "data_scientist"}, {"solicitudes": [{"id": "x", "tablas": ["silver_credito.cuentas_tarjeta"]}]})
    res = OutputGuardrail(deps).check("Tu solicitud previa sobre silver_credito.cuentas_tarjeta sigue pendiente.", run)
    assert res.blocked is False


async def test_output_guard_accepts_real_catalog_tables_and_blocks_invented(deps):
    from steward_agents.runctx import RunContext

    tablas = await deps.ensure_catalog_tables()
    assert "silver_credito.cuentas_tarjeta" in tablas
    run = RunContext(usuario="andres", session_id="s-cat", trace_id="t-cat")
    run.seen_tables |= tablas
    assert deps.out_guard.check("Te sugiero gold_ventas.ventas_diarias.", run).blocked is False
    assert deps.out_guard.check("Usa silver_inventada.tabla_falsa.", run).blocked is True


async def test_clasificar_fails_closed_with_503(client, monkeypatch):
    import steward_agents.service as svc
    monkeypatch.setattr(svc, "parse_classification", lambda _t: None)
    r = await client.post("/v1/clasificar", json={"tabla": "silver_credito.cuentas_tarjeta", "columna": "cedula_cliente"},
                          headers={"X-Steward-User": "svc_clasificador"})
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "clasificacion_no_disponible" and r.headers["retry-after"] == "60"
