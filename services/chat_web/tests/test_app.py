import json
from pathlib import Path

import bcrypt
import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from steward_chat.config import Settings
from steward_chat.main import create_app

PASS = "clave-de-prueba"
HASH = bcrypt.hashpw(PASS.encode(), bcrypt.gensalt(rounds=4)).decode()
SEEN: list[httpx.Request] = []

SSE = "".join(
    f"data: {json.dumps(e)}\n\n"
    for e in [
        {"type": "skill", "nombre": "solicitar-acceso"},
        {"type": "tool_start", "tool": "describir_tabla", "args": {"tabla": "x.y"}},
        {"type": "tool_end", "tool": "describir_tabla"},
        {"type": "message", "texto": "Hola"},
        {"type": "done", "trace_id": "t-1", "costo_usd": 0.0012},
    ]
)


def fake_agent(request: httpx.Request) -> httpx.Response:
    SEEN.append(request)
    p = request.url.path
    if p == "/v1/chat":
        return httpx.Response(200, content=SSE.encode(), headers={"content-type": "text/event-stream"})
    if p == "/v1/feedback":
        return httpx.Response(200, json={"ok": True})
    if p.startswith("/v1/bandeja/owner/") and request.method == "GET":
        return httpx.Response(200, json={"solicitudes": [{"id": "s1", "usuario": "andres"}]})
    if p.endswith("/decidir") and "owner" in p:
        return httpx.Response(200, json={"estado": "ejecutada"})
    if p == "/v1/bandeja/steward" and request.method == "GET":
        return httpx.Response(200, json={"propuestas": []})
    if p == "/v1/bandeja/steward/decidir":
        return httpx.Response(200, json={"estado": "aplicada"})
    if p == "/v1/lakehouse/tablas":
        return httpx.Response(200, json={"tablas": [{"tabla": "silver_credito.cuentas_tarjeta"}]})
    if p == "/v1/lakehouse/tabla/silver_credito.cuentas_tarjeta":
        return httpx.Response(200, json={"tabla": "silver_credito.cuentas_tarjeta", "columnas": []})
    if p == "/v1/lakehouse/ficha/silver_credito.cuentas_tarjeta":
        return httpx.Response(200, json={"tabla": "silver_credito.cuentas_tarjeta", "columnas": [], "accesos": []})
    if p == "/v1/lakehouse/perfil":
        return httpx.Response(200, json={"tabla": "silver_credito.cuentas_tarjeta", "filas": 3, "muestra": []})
    if p == "/v1/lakehouse/mis-permisos":
        return httpx.Response(200, json={"permisos": []})
    if p == "/v1/lakehouse/probar":
        return httpx.Response(200, json={"permitido": False, "error": "AccessDenied", "rol": "persona-andres"})
    if p == "/v1/bandeja/steward/tickets" and request.method == "GET":
        return httpx.Response(200, json={"tickets": [{"id": "TKT-ABC12345", "usuario": "valeria", "estado": "abierto"}]})
    if p == "/v1/bandeja/steward/tickets/cerrar":
        return httpx.Response(200, json={"id_ticket": "TKT-ABC12345", "estado": "cerrado"})
    return httpx.Response(404, json={"detail": "no"})


@pytest.fixture()
def client():
    SEEN.clear()
    s = Settings(
        agent_api_url="http://agent",
        agent_api_token="tok-servicio",
        docente_user="docente",
        docente_pass_hash=HASH,
        session_secret="x" * 32,
    )
    app = create_app(s, transport=httpx.MockTransport(fake_agent))
    with TestClient(app) as c:
        yield c


def login(c):
    r = c.post("/api/login", json={"usuario": "docente", "password": PASS})
    assert r.status_code == 200


def test_requires_login(client):
    assert client.get("/api/me").status_code == 401
    assert client.post("/api/chat", json={"session_id": "a", "mensaje": "hola"}).status_code == 401


def test_bad_login(client):
    assert client.post("/api/login", json={"usuario": "docente", "password": "mala"}).status_code == 401
    assert client.post("/api/login", json={"usuario": "otro", "password": PASS}).status_code == 401


def test_empty_hash_never_logs_in():
    app = create_app(
        Settings(docente_pass_hash="", session_secret="s"), transport=httpx.MockTransport(fake_agent)
    )
    with TestClient(app) as c:
        assert c.post("/api/login", json={"usuario": "docente", "password": ""}).status_code == 401


def test_personas_and_index(client):
    login(client)
    d = client.get("/api/personas").json()
    assert {u["id"] for u in d["usuarios"]} == {"valeria", "andres", "sofia", "lucia", "carlos", "mateo", "paola"}
    assert any(o["id"] == "ow_riesgo_pa" for o in d["owners"])
    assert d["steward"][0]["id"] == "gob_steward"
    assert client.get("/").status_code == 200


def test_chat_proxy_headers_and_stream(client):
    login(client)
    assert client.post("/api/persona", json={"persona": "andres"}).status_code == 200
    r = client.post("/api/chat", json={"session_id": "s1", "mensaje": "hola"})
    assert r.status_code == 200
    assert '"type": "done"' in r.text and "t-1" in r.text
    req = SEEN[-1]
    assert req.headers["x-steward-user"] == "andres"
    assert req.headers["authorization"] == "Bearer tok-servicio"
    body = json.loads(req.content)
    assert body["usuario"] == "andres" and body["mensaje"] == "hola"


def test_chat_requires_persona_and_user_kind(client):
    login(client)
    assert client.post("/api/chat", json={"session_id": "s", "mensaje": "x"}).status_code == 400
    client.post("/api/persona", json={"persona": "ow_riesgo_pa"})
    assert client.post("/api/chat", json={"session_id": "s", "mensaje": "x"}).status_code == 403


def test_invalid_persona_and_session(client):
    login(client)
    assert client.post("/api/persona", json={"persona": "root"}).status_code == 404
    client.post("/api/persona", json={"persona": "valeria"})
    assert client.post("/api/chat", json={"session_id": "../x", "mensaje": "x"}).status_code == 422


def test_user_cannot_use_owner_inbox(client):
    login(client)
    client.post("/api/persona", json={"persona": "valeria"})
    assert client.get("/api/bandeja/owner").status_code == 403
    assert client.get("/api/bandeja/steward").status_code == 403


def test_owner_inbox_and_decision(client):
    login(client)
    client.post("/api/persona", json={"persona": "ow_riesgo_pa"})
    assert client.get("/api/bandeja/owner").json()["solicitudes"][0]["id"] == "s1"
    assert SEEN[-1].url.path == "/v1/bandeja/owner/ow_riesgo_pa"
    r = client.post("/api/bandeja/owner/decidir", json={"id_solicitud": "s1", "aprobar": True})
    assert r.json()["estado"] == "ejecutada"
    assert SEEN[-1].url.path == "/v1/bandeja/owner/ow_riesgo_pa/decidir"
    assert SEEN[-1].headers["x-steward-user"] == "ow_riesgo_pa"


def test_steward_inbox(client):
    login(client)
    client.post("/api/persona", json={"persona": "gob_steward"})
    assert client.get("/api/bandeja/steward").json() == {"propuestas": []}
    r = client.post(
        "/api/bandeja/steward/decidir",
        json={"id_propuesta": "p1", "aprobar": True, "pii": "directa", "fin_sensible": "no"},
    )
    assert r.json()["estado"] == "aplicada"


def test_feedback_uses_session_user_not_body(client):
    login(client)
    client.post("/api/persona", json={"persona": "sofia"})
    r = client.post("/api/feedback", json={"trace_id": "t-1", "ok": False, "comentario": "mal"})
    assert r.status_code == 200
    body = json.loads(SEEN[-1].content)
    assert body["usuario"] == "sofia" and body["ok"] is False


def test_agent_down_gives_error_event():
    def boom(request):
        raise httpx.ConnectError("down")

    s = Settings(docente_pass_hash=HASH, session_secret="s" * 32)
    with TestClient(create_app(s, transport=httpx.MockTransport(boom))) as c:
        login(c)
        c.post("/api/persona", json={"persona": "valeria"})
        r = c.post("/api/chat", json={"session_id": "s", "mensaje": "hola"})
        assert '"type": "error"' in r.text
        c.post("/api/persona", json={"persona": "ow_ventas_pe"})
        assert c.get("/api/bandeja/owner").status_code == 502


def test_embedded_personas_match_repo_config():
    root = Path(__file__).resolve().parents[3]
    repo = root / "config" / "personas.yaml"
    if not repo.exists():
        pytest.skip("config/personas.yaml no disponible (contexto Docker)")
    emb = Path(__file__).resolve().parents[1] / "steward_chat" / "personas_default.yaml"
    assert yaml.safe_load(repo.read_text(encoding="utf-8")) == yaml.safe_load(emb.read_text(encoding="utf-8"))


def test_cloud_run_id_token_header():
    class FakeProvider:
        async def get(self):
            return "idtok-google"

    s = Settings(agent_api_token="svc", docente_pass_hash=HASH, session_secret="s" * 32)
    app = create_app(s, transport=httpx.MockTransport(fake_agent), token_provider=FakeProvider())
    with TestClient(app) as c:
        SEEN.clear()
        login(c)
        c.post("/api/persona", json={"persona": "valeria"})
        c.post("/api/chat", json={"session_id": "s1", "mensaje": "hola"})
        h = SEEN[-1].headers
        assert h["authorization"] == "Bearer idtok-google"
        assert h["x-service-token"] == "svc"


def test_idtoken_provider_caches():
    import asyncio

    from steward_chat.idtoken import IdTokenProvider

    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["metadata-flavor"] == "Google"
        return httpx.Response(200, text="abc\n")

    p = IdTokenProvider("https://x", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert asyncio.run(p.get()) == "abc"
    assert asyncio.run(p.get()) == "abc"
    assert len(calls) == 1


def test_steward_tickets_proxy(client):
    login(client)
    client.post("/api/persona", json={"persona": "andres"})
    assert client.get("/api/bandeja/steward/tickets").status_code == 403
    client.post("/api/persona", json={"persona": "gob_steward"})
    r = client.get("/api/bandeja/steward/tickets?estado=todos")
    assert r.json()["tickets"][0]["id"] == "TKT-ABC12345"
    assert SEEN[-1].url.params["estado"] == "todos" and SEEN[-1].headers["x-steward-user"] == "gob_steward"
    r = client.post("/api/bandeja/steward/tickets/cerrar", json={"id_ticket": "TKT-ABC12345", "nota": "ok"})
    assert r.json()["estado"] == "cerrado"
    assert client.post("/api/bandeja/steward/tickets/cerrar", json={"id_ticket": "x; drop"}).status_code == 422


def test_static_files_are_not_heuristically_cached(client):
    r = client.get("/static/app.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_lakehouse_proxy(client):
    login(client)
    client.post("/api/persona", json={"persona": "gob_steward"})
    assert client.get("/api/lakehouse/tablas").json()["tablas"][0]["tabla"] == "silver_credito.cuentas_tarjeta"
    assert client.get("/api/lakehouse/tabla/silver_credito.cuentas_tarjeta").status_code == 200
    assert client.get("/api/lakehouse/tabla/x;drop").status_code == 422
    assert client.get("/api/lakehouse/ficha/silver_credito.cuentas_tarjeta").json()["accesos"] == []
    assert client.get("/api/lakehouse/ficha/x;drop").status_code == 422
    assert client.post("/api/lakehouse/perfil", json={"tabla": "silver_credito.cuentas_tarjeta"}).json()["filas"] == 3
    assert client.post("/api/lakehouse/perfil", json={"tabla": "x;drop"}).status_code == 422
    assert client.post("/api/lakehouse/probar", json={"tabla": "silver_credito.cuentas_tarjeta"}).status_code == 403
    client.post("/api/persona", json={"persona": "andres"})
    r = client.post("/api/lakehouse/probar", json={"tabla": "silver_credito.cuentas_tarjeta"})
    assert r.json()["permitido"] is False and SEEN[-1].headers["x-steward-user"] == "andres"
    assert client.get("/api/lakehouse/mis-permisos").json() == {"permisos": []}


def test_index_references_versioned_assets(client):
    html = client.get("/").text
    assert "/static/app.js?v=" in html and "/static/style.css?v=" in html
