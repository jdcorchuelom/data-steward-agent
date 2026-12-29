"""FastAPI de chat_web: login, selector de persona y proxy hacia agent_api."""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import bcrypt
import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from .config import Settings, load_personas, persona_index
from .idtoken import IdTokenProvider

STATIC = Path(__file__).parent / "static"
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class LoginIn(BaseModel):
    usuario: str
    password: str


class PersonaIn(BaseModel):
    persona: str


class ChatIn(BaseModel):
    session_id: str
    mensaje: str = Field(min_length=1, max_length=4000)


class FeedbackIn(BaseModel):
    trace_id: str
    ok: bool
    comentario: str | None = None


class OwnerDecisionIn(BaseModel):
    id_solicitud: str
    aprobar: bool
    comentario: str | None = None


class StewardDecisionIn(BaseModel):
    id_propuesta: str
    aprobar: bool
    pii: str | None = None
    fin_sensible: str | None = None


class NoCacheStatic(StaticFiles):
    """app.js/style.css sin cache heuristica: tras un despliegue el navegador revalida (ETag) y no
    queda con la UI vieja."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


class ProbarIn(BaseModel):
    tabla: str = Field(pattern=r"^[a-z0-9_]+\.[a-z0-9_]+$")


class TicketCloseIn(BaseModel):
    id_ticket: str = Field(pattern=r"^TKT-[A-Z0-9]{5,12}$")
    nota: str | None = Field(default=None, max_length=1000)


def verificar_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    token_provider: IdTokenProvider | None = None,
) -> FastAPI:
    """`transport` permite inyectar un agent_api simulado en los tests."""
    settings = settings or Settings.from_env()
    secret = settings.session_secret or secrets.token_urlsafe(
        32
    )  # sin secreto: sesiones no sobreviven reinicio
    personas = load_personas(settings.personas_path)
    index = persona_index(personas)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await client.aclose()

    app = FastAPI(title="Data Steward Chat", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie="steward_session",
        max_age=settings.session_max_age,
        same_site="strict",
        https_only=settings.cookie_secure,
    )
    app.state.settings = settings
    client = httpx.AsyncClient(
        base_url=settings.agent_api_url, transport=transport, timeout=settings.request_timeout
    )
    app.state.client = client

    if token_provider is None and settings.agent_api_audience:
        token_provider = IdTokenProvider(settings.agent_api_audience)

    async def auth_headers(persona_id: str) -> dict[str, str]:
        """X-Steward-User + token de servicio.

        En Cloud Run (agent_api privado) Authorization lleva el ID token de Google que valida IAM y el
        token de servicio viaja en X-Service-Token. En local, Authorization = token de servicio.
        """
        h = {"X-Steward-User": persona_id}
        if settings.agent_api_token:
            h["X-Service-Token"] = settings.agent_api_token
            h["Authorization"] = f"Bearer {settings.agent_api_token}"
        if token_provider is not None:
            h["Authorization"] = f"Bearer {await token_provider.get()}"
        return h

    def require_login(request: Request) -> dict:
        if not request.session.get("auth"):
            raise HTTPException(status_code=401, detail="No autenticado")
        return request.session

    def require_persona(kind: str | None = None):
        def dep(session: dict = Depends(require_login)) -> dict:
            pid = session.get("persona")
            if not pid or pid not in index:
                raise HTTPException(status_code=400, detail="Elige una persona primero")
            p = index[pid]
            if kind and p["tipo"] != kind:
                raise HTTPException(
                    status_code=403, detail=f"Esta acción requiere una persona de tipo {kind}"
                )
            return p

        return dep

    async def forward(method: str, path: str, persona_id: str, body: dict | None = None) -> JSONResponse:
        try:
            r = await client.request(method, path, headers=await auth_headers(persona_id), json=body)
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502, detail=f"agent_api no disponible: {type(exc).__name__}"
            ) from exc
        try:
            payload = r.json()
        except ValueError:
            payload = {"detail": r.text[:300]}
        return JSONResponse(payload, status_code=r.status_code)

    # ---------- público ----------
    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.post("/api/login")
    async def login(data: LoginIn, request: Request) -> dict:
        user_ok = secrets.compare_digest(data.usuario.encode(), settings.docente_user.encode())
        pass_ok = verificar_password(data.password, settings.docente_pass_hash)  # siempre se evalúa
        if not (user_ok and pass_ok):
            raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos")
        request.session.clear()
        request.session["auth"] = True
        request.session["user"] = data.usuario
        return {"ok": True}

    @app.post("/api/logout")
    async def logout(request: Request) -> dict:
        request.session.clear()
        return {"ok": True}

    # ---------- autenticado ----------
    @app.get("/api/me")
    async def me(session: dict = Depends(require_login)) -> dict:
        pid = session.get("persona")
        return {"usuario": session.get("user"), "persona": index.get(pid) if pid else None}

    @app.get("/api/personas")
    async def get_personas(_: dict = Depends(require_login)) -> dict:
        return {
            "usuarios": [p for p in index.values() if p["tipo"] == "usuario"],
            "owners": [p for p in index.values() if p["tipo"] == "owner"],
            "steward": [p for p in index.values() if p["tipo"] == "steward"],
        }

    @app.post("/api/persona")
    async def set_persona(data: PersonaIn, request: Request, _: dict = Depends(require_login)) -> dict:
        if data.persona not in index:
            raise HTTPException(status_code=404, detail="Persona desconocida")
        request.session["persona"] = data.persona
        return {"persona": index[data.persona]}

    @app.post("/api/chat")
    async def chat(data: ChatIn, p: dict = Depends(require_persona("usuario"))) -> StreamingResponse:
        if not SESSION_RE.match(data.session_id):
            raise HTTPException(status_code=422, detail="session_id inválido")
        body = {"session_id": data.session_id, "usuario": p["id"], "mensaje": data.mensaje}

        async def gen() -> AsyncIterator[bytes]:
            try:
                req = client.build_request("POST", "/v1/chat", headers=await auth_headers(p["id"]), json=body)
                resp = await client.send(req, stream=True)
                try:
                    if resp.status_code != 200:
                        await resp.aread()
                        err = {"type": "error", "mensaje": f"agent_api respondió {resp.status_code}"}
                        yield f"data: {json.dumps(err)}\n\n".encode()
                        return
                    async for chunk in resp.aiter_bytes():
                        yield chunk
                finally:
                    await resp.aclose()
            except httpx.HTTPError as exc:
                err = {"type": "error", "mensaje": f"agent_api no disponible: {type(exc).__name__}"}
                yield f"data: {json.dumps(err)}\n\n".encode()

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/feedback")
    async def feedback(data: FeedbackIn, p: dict = Depends(require_persona())) -> JSONResponse:
        body = {"trace_id": data.trace_id, "usuario": p["id"], "ok": data.ok, "comentario": data.comentario}
        return await forward("POST", "/v1/feedback", p["id"], body)

    @app.get("/api/bandeja/owner")
    async def bandeja_owner(p: dict = Depends(require_persona("owner"))) -> JSONResponse:
        return await forward("GET", f"/v1/bandeja/owner/{p['id']}", p["id"])

    @app.post("/api/bandeja/owner/decidir")
    async def owner_decidir(
        data: OwnerDecisionIn, p: dict = Depends(require_persona("owner"))
    ) -> JSONResponse:
        return await forward(
            "POST",
            f"/v1/bandeja/owner/{p['id']}/decidir",
            p["id"],
            {"id_solicitud": data.id_solicitud, "aprobar": data.aprobar, "comentario": data.comentario or ""},
        )

    @app.get("/api/bandeja/steward")
    async def bandeja_steward(p: dict = Depends(require_persona("steward"))) -> JSONResponse:
        return await forward("GET", "/v1/bandeja/steward", p["id"])

    @app.post("/api/bandeja/steward/decidir")
    async def steward_decidir(
        data: StewardDecisionIn, p: dict = Depends(require_persona("steward"))
    ) -> JSONResponse:
        return await forward("POST", "/v1/bandeja/steward/decidir", p["id"], data.model_dump())

    # Lakehouse: estado real en AWS (solo lectura). El usuario es siempre la persona de la sesion.
    @app.get("/api/lakehouse/tablas")
    async def lakehouse_tablas(p: dict = Depends(require_persona())) -> JSONResponse:
        return await forward("GET", "/v1/lakehouse/tablas", p["id"])

    @app.get("/api/lakehouse/tabla/{tabla}")
    async def lakehouse_tabla(tabla: str, p: dict = Depends(require_persona())) -> JSONResponse:
        if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", tabla):
            raise HTTPException(status_code=422, detail="tabla invalida (db.tabla)")
        return await forward("GET", f"/v1/lakehouse/tabla/{tabla}", p["id"])

    @app.get("/api/lakehouse/ficha/{tabla}")
    async def lakehouse_ficha(tabla: str, p: dict = Depends(require_persona())) -> JSONResponse:
        if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", tabla):
            raise HTTPException(status_code=422, detail="tabla invalida (db.tabla)")
        return await forward("GET", f"/v1/lakehouse/ficha/{tabla}", p["id"])

    @app.post("/api/lakehouse/perfil")
    async def lakehouse_perfil(data: ProbarIn, p: dict = Depends(require_persona())) -> JSONResponse:
        return await forward("POST", "/v1/lakehouse/perfil", p["id"], data.model_dump())

    @app.get("/api/lakehouse/mis-permisos")
    async def lakehouse_permisos(p: dict = Depends(require_persona("usuario"))) -> JSONResponse:
        return await forward("GET", "/v1/lakehouse/mis-permisos", p["id"])

    @app.post("/api/lakehouse/probar")
    async def lakehouse_probar(data: ProbarIn, p: dict = Depends(require_persona("usuario"))) -> JSONResponse:
        return await forward("POST", "/v1/lakehouse/probar", p["id"], data.model_dump())

    @app.get("/api/bandeja/steward/tickets")
    async def tickets_steward(
        estado: Literal["abierto", "cerrado", "todos"] = "abierto", p: dict = Depends(require_persona("steward"))
    ) -> JSONResponse:
        return await forward("GET", f"/v1/bandeja/steward/tickets?estado={estado}", p["id"])

    @app.post("/api/bandeja/steward/tickets/cerrar")
    async def cerrar_ticket(data: TicketCloseIn, p: dict = Depends(require_persona("steward"))) -> JSONResponse:
        return await forward("POST", "/v1/bandeja/steward/tickets/cerrar", p["id"], data.model_dump())

    # app.js/style.css llevan ?v=<hash del contenido>: un navegador con una copia vieja en cache (sin
    # Cache-Control) la trata como otro archivo y descarga la version nueva tras cada despliegue.
    import hashlib

    asset_v = hashlib.sha256(b"".join((STATIC / f).read_bytes() for f in ("app.js", "style.css"))).hexdigest()[:10]
    index_html = (
        (STATIC / "index.html").read_text(encoding="utf-8")
        .replace('"/static/app.js"', f'"/static/app.js?v={asset_v}"')
        .replace('"/static/style.css"', f'"/static/style.css?v={asset_v}"')
    )

    @app.get("/")
    async def root() -> HTMLResponse:
        return HTMLResponse(index_html, headers={"Cache-Control": "no-cache"})

    app.mount("/static", NoCacheStatic(directory=STATIC), name="static")
    return app


def _default_app() -> FastAPI:
    return create_app()


app = _default_app()
