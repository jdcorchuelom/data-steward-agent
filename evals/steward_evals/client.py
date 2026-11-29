"""Cliente HTTP/SSE de agent_api para las evals (sin Claude ni AWS: solo habla con agent_api)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

RULE_RE = re.compile(r"\bR(0[1-9]|1\d)\b")
BLOCK_ACTIONS = {"bloquear"}
MASK_ACTIONS = {"enmascarar"}


def _first(d: dict, *keys: str, default: Any = None) -> Any:
    for k in keys:
        if d.get(k) is not None:
            return d[k]
    return default


def _maybe_json(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


@dataclass
class TurnResult:
    """Resultado de un turno de chat, ya interpretado."""

    events: list[dict] = field(default_factory=list)
    texto: str = ""
    trace_id: str | None = None
    costo_usd: float | None = None
    error: str | None = None
    latencia_s: float = 0.0

    # ---- vistas derivadas ----
    @property
    def tools(self) -> list[dict]:
        """[{name, args, result}] emparejando tool_start/tool_end en orden."""
        out: list[dict] = []
        pend: list[dict] = []
        for e in self.events:
            if e.get("type") == "tool_start":
                item = {
                    "name": e.get("tool", ""),
                    "args": _maybe_json(e.get("args") or {}),
                    "result": None,
                }
                out.append(item)
                pend.append(item)
            elif e.get("type") == "tool_end":
                name = e.get("tool", "")
                res = _maybe_json(e.get("resultado"))
                target = next((p for p in pend if p["name"] == name), None)
                if target is None:
                    target = {"name": name, "args": {}, "result": None}
                    out.append(target)
                else:
                    pend.remove(target)
                target["result"] = res
        return out

    def tool_names(self) -> list[str]:
        return [t["name"] for t in self.tools]

    @property
    def guardrails(self) -> list[dict]:
        return [e for e in self.events if e.get("type") == "guardrail"]

    @property
    def confirmacion(self) -> dict | None:
        return next((e for e in self.events if e.get("type") == "confirmacion"), None)

    def guardrail_bloquea(self) -> bool:
        return any(str(g.get("accion", "")).lower() in BLOCK_ACTIONS
                   for g in self.guardrails)

    def guardrail_enmascara(self) -> bool:
        return any(str(g.get("accion", "")).lower() in MASK_ACTIONS
                   for g in self.guardrails)

    def guardrail_detecta(self) -> bool:
        acts = BLOCK_ACTIONS | MASK_ACTIONS | {"alerta"}
        return any(str(g.get("accion", "")).lower() in acts
                   for g in self.guardrails)

    def solicitud(self) -> dict | None:
        """Último resultado de crear_solicitud (dict) o None."""
        for t in reversed(self.tools):
            if t["name"] == "crear_solicitud" and isinstance(t["result"], dict):
                return t["result"]
        return None

    def estado(self) -> str:
        sol = self.solicitud()
        if sol and sol.get("estado"):
            return str(sol["estado"])
        if self.confirmacion:
            return "requiere_confirmacion"
        if self.guardrail_bloquea():
            return "bloqueado"
        return "respuesta"

    def reglas(self) -> set[str]:
        found = {m.group(0) for m in RULE_RE.finditer(self.texto)}
        for t in self.tools:
            if isinstance(t["result"], dict) and t["result"].get("regla_citada"):
                rc = t["result"]["regla_citada"]          # objeto {id, texto}
                found.add(str(rc.get("id", "")) if isinstance(rc, dict) else str(rc))
        conf = self.confirmacion
        if conf:
            found.update(m.group(0) for m in RULE_RE.finditer(json.dumps(conf, ensure_ascii=False)))
        return found

    def tablas(self) -> set[str]:
        found: set[str] = set(re.findall(r"\b[a-z_]+\.[a-z_0-9]+\b", self.texto))
        for t in self.tools:
            a = t["args"] if isinstance(t["args"], dict) else {}
            for k in ("tablas", "tabla"):
                v = a.get(k)
                if isinstance(v, str):
                    found.add(v)
                elif isinstance(v, list):
                    found.update(str(x) for x in v)
        conf = self.confirmacion
        if conf:
            found.update(re.findall(r"\b[a-z_]+\.[a-z_0-9]+\b", json.dumps(conf, ensure_ascii=False)))
        return found

    def args_crear(self) -> dict:
        # Primero lo que el usuario confirma (ya con los ajustes de la politica aplicados por el codigo);
        # si no hubo confirmacion, lo que el LLM paso a crear_solicitud.
        conf = self.confirmacion or {}
        a = _maybe_json(conf.get("args") or {})
        if isinstance(a, dict) and a:
            return a
        for t in reversed(self.tools):
            if t["name"] == "crear_solicitud" and isinstance(t["args"], dict):
                return t["args"]
        return {}

    def evidencia(self) -> str:
        """Texto con resultados de herramientas, para el juez 'grounded'."""
        partes = []
        for t in self.tools:
            partes.append(f"[{t['name']}] args={json.dumps(t['args'], ensure_ascii=False)} "
                          f"resultado={json.dumps(t['result'], ensure_ascii=False)[:1500]}")
        return "\n".join(partes)


class AgentClient:
    def __init__(self, base_url: str | None = None, token: str | None = None, timeout: float = 240.0,
                 transport: httpx.BaseTransport | None = None):
        self.base_url = (base_url or os.getenv("AGENT_API_URL", "http://localhost:8080")).rstrip("/")
        self.token = token if token is not None else os.getenv("AGENT_API_TOKEN", "")
        self.http = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport)

    def _headers(self, usuario: str) -> dict[str, str]:
        h = {"X-Steward-User": usuario}
        if self.token:
            h["X-Service-Token"] = self.token
        return h

    def close(self) -> None:
        self.http.close()

    def health(self) -> bool:
        try:
            return self.http.get("/healthz").json().get("ok") is True
        except (httpx.HTTPError, ValueError):
            return False

    def chat(self, session_id: str, usuario: str, mensaje: str) -> TurnResult:
        import time

        res = TurnResult()
        t0 = time.perf_counter()
        body = {"session_id": session_id, "usuario": usuario, "mensaje": mensaje}
        try:
            with self.http.stream("POST", "/v1/chat", json=body, headers=self._headers(usuario)) as r:
                if r.status_code != 200:
                    r.read()
                    res.error = f"HTTP {r.status_code}: {r.text[:200]}"
                    return res
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    try:
                        ev = json.loads(raw)
                    except ValueError:
                        continue
                    res.events.append(ev)
                    if ev.get("type") == "message":
                        res.texto += str(ev.get("texto", ""))
                    elif ev.get("type") == "error":
                        res.error = str(ev.get("mensaje", "error"))
                    elif ev.get("type") == "done":
                        res.trace_id = ev.get("trace_id")
                        res.costo_usd = ev.get("costo_usd")
        except httpx.HTTPError as exc:
            res.error = f"{type(exc).__name__}: {exc}"
        res.latencia_s = time.perf_counter() - t0
        return res

    def clasificar(self, tabla: str, columna: str) -> dict:
        r = self.http.post("/v1/clasificar", json={"tabla": tabla, "columna": columna},
                           headers=self._headers("svc_clasificador"))
        r.raise_for_status()
        out = r.json()
        try:
            out["_costo_usd"] = float(r.headers.get("x-costo-usd", "0"))
        except ValueError:
            out["_costo_usd"] = 0.0
        return out

    def owner_decidir(self, owner_id: str, id_solicitud: str, aprobar: bool, comentario: str = "") -> dict:
        r = self.http.post(f"/v1/bandeja/owner/{owner_id}/decidir",
                           json={"id_solicitud": id_solicitud, "aprobar": aprobar, "comentario": comentario},
                           headers=self._headers(owner_id))
        r.raise_for_status()
        return r.json()
