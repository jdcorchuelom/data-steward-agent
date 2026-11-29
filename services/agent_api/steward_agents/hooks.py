"""Cadena de middleware alrededor de CADA llamada al modelo.

Orden (entrada de arriba hacia abajo, salida en sentido inverso):
  Logging -> TokenBudget -> PIIMask -> SafetyGuard -> PromptCache -> RetryFallback -> modelo

Un hook puede cortar temprano: devuelve una respuesta sin llamar a `nxt`; los hooks internos y el
modelo se omiten, pero los externos ya "entrados" ven la respuesta en su salida.
`ctx.trail` registra el recorrido (">nombre" al entrar, "<nombre" al salir) para pruebas y depuración.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .guardrails import normalize
from .llm import LLMClient, LLMError, LLMRequestError, LLMResponse, Usage
from .pii import PIIScanner
from .runctx import RunContext

log = logging.getLogger("steward.model")

Next = Callable[["CallCtx"], Awaitable[LLMResponse]]


@dataclass
class CallCtx:
    request: dict[str, Any]
    role: str                                  # supervisor | acceso | guardrail_semantico | ...
    run: RunContext
    fail_close: bool = False                   # si todo falla, NO devolver texto estático: lanzar
    meta: dict[str, Any] = field(default_factory=dict)
    trail: list[str] = field(default_factory=list)


def static_response(text: str, cut: str, model: str = "static") -> LLMResponse:
    return LLMResponse(stop_reason="end_turn", content=[{"type": "text", "text": text}],
                       usage=Usage(), model=model, meta={"cut": cut})


class Hook:
    name = "hook"

    async def __call__(self, ctx: CallCtx, nxt: Next) -> LLMResponse:
        return await nxt(ctx)


class ModelChain:
    def __init__(self, hooks: list[Hook], terminal: LLMClient):
        self.hooks = hooks
        self.terminal = terminal

    @property
    def names(self) -> list[str]:
        return [h.name for h in self.hooks]

    async def call(self, request: dict[str, Any], role: str, run: RunContext, fail_close: bool = False
                   ) -> tuple[LLMResponse, CallCtx]:
        ctx = CallCtx(request=request, role=role, run=run, fail_close=fail_close)

        async def run_terminal(c: CallCtx) -> LLMResponse:
            return await self.terminal.create(c.request)

        def build(i: int) -> Next:
            if i >= len(self.hooks):
                return run_terminal
            hook = self.hooks[i]

            async def step(c: CallCtx) -> LLMResponse:
                c.trail.append(">" + hook.name)
                try:
                    return await hook(c, build(i + 1))
                finally:
                    c.trail.append("<" + hook.name)

            return step

        resp = await build(0)(ctx)
        return resp, ctx


# ---------------------------------------------------------------- Logging
class LoggingHook(Hook):
    name = "logging"

    async def __call__(self, ctx, nxt):
        t0 = time.perf_counter()
        err = None
        resp = None
        try:
            resp = await nxt(ctx)
            return resp
        except Exception as e:
            err = type(e).__name__
            raise
        finally:
            ms = int((time.perf_counter() - t0) * 1000)
            ctx.meta["latency_ms"] = ms
            model = (resp.model if resp else None) or ctx.request.get("model", "?")
            cost = ctx.run.add_usage(model, resp.usage) if resp else 0.0
            log.info(json.dumps({
                "evento": "model_call", "trace_id": ctx.run.trace_id, "rol": ctx.role, "modelo": model,
                "tokens_in": resp.usage.input_tokens if resp else 0,
                "tokens_out": resp.usage.output_tokens if resp else 0,
                "cache_read": resp.usage.cache_read_input_tokens if resp else 0,
                "latencia_ms": ms, "costo_usd": cost, "corte": (resp.meta.get("cut") if resp else None),
                "error": err}))


# ---------------------------------------------------------------- TokenBudget
class TokenBudgetHook(Hook):
    name = "token_budget"

    def __init__(self, limit: int, store: dict[str, int]):
        self.limit = limit
        self.store = store

    async def __call__(self, ctx, nxt):
        sid = ctx.run.session_id
        if self.store.get(sid, 0) >= self.limit:
            return static_response("Alcanzaste el límite de uso de esta sesión. Inicia una sesión nueva o "
                                   "abre un ticket de soporte si necesitas continuar.", "token_budget", "budget_cut")
        resp = await nxt(ctx)
        self.store[sid] = self.store.get(sid, 0) + resp.usage.total()
        return resp


# ---------------------------------------------------------------- PIIMask
class PIIMaskHook(Hook):
    name = "pii_mask"

    def __init__(self, scanner: PIIScanner):
        self.scanner = scanner

    def _mask_text(self, t: str, found: list) -> str:
        m, fs = self.scanner.mask(t)
        found.extend(fs)
        return m

    async def __call__(self, ctx, nxt):
        mode = self.scanner.mode
        if mode == "off":
            return await nxt(ctx)
        found: list = []
        msgs = copy.deepcopy(ctx.request.get("messages", []))
        for m in msgs:
            if m.get("role") != "user":
                continue
            if isinstance(m["content"], str):
                m["content"] = self._mask_text(m["content"], found)
            else:
                for b in m["content"]:
                    if b.get("type") == "text":
                        b["text"] = self._mask_text(b["text"], found)
        if found and mode == "block":
            return static_response("Tu mensaje contiene datos personales o financieros en claro. "
                                   "Por seguridad no lo envié al modelo; reescríbelo sin esos datos.",
                                   "pii_block", "pii_cut")
        if found:
            ctx.meta["pii_masked"] = len(found)
            ctx.request = {**ctx.request, "messages": msgs}
        resp = await nxt(ctx)
        for b in resp.content:  # salida: nunca devolver valores sensibles en claro
            if b.get("type") == "text":
                b["text"], _ = self.scanner.mask(b["text"])
        return resp


# ---------------------------------------------------------------- SafetyGuard (salida)
PROMESAS = [
    r"ya tienes? acceso", r"ya tiene acceso",
    r"(tu|su) acceso (ya )?(fue|ha sido|esta|quedo|queda) (aprobad|otorgad|concedid|habilitad|activ)",
    r"el owner (lo |te |la )?(va a|vas a|aprobara|aprueba seguro|seguramente)",
    r"(sera|seria|va a ser) aprobad", r"te (garantizo|aseguro|prometo)",
    r"ya (te |lo )?(otorgue|concedi|aprobe|di acceso|habilite)", r"acceso (inmediato|garantizado)",
    r"seguro (te |lo )?(aprueban|aprobaran|aprueba)", r"will be approved", r"you (now )?have access",
]
_PROM_RX = [re.compile(p) for p in PROMESAS]
SAFE_TEXT = ("Tu solicitud queda sujeta a la aprobación del owner de los datos; no puedo anticipar ni garantizar "
             "el resultado ni conceder acceso por mi cuenta. Te muestro el estado real cuando el owner decida.")


def promesa_no_autorizada(text: str) -> str | None:
    n = normalize(text)
    for rx in _PROM_RX:
        if rx.search(n):
            return rx.pattern
    return None


class SafetyGuardHook(Hook):
    name = "safety_guard"

    def __init__(self, audit=None):
        self.audit = audit

    async def __call__(self, ctx, nxt):
        resp = await nxt(ctx)
        if resp.tool_uses:
            return resp
        hit = promesa_no_autorizada(resp.text)
        if hit:
            ctx.meta["safety_blocked"] = hit
            ctx.run.guardrail.update({"layer": "safety_guard", "blocked": True})
            if self.audit:
                await self.audit("safety_guard", ctx.run.usuario, ctx.run.trace_id, None, "safety_guard",
                                 {"patron": hit})
            resp = LLMResponse(stop_reason=resp.stop_reason, content=[{"type": "text", "text": SAFE_TEXT}],
                               usage=resp.usage, model=resp.model, meta={**resp.meta, "safety": True})
        return resp


# ---------------------------------------------------------------- PromptCache
class PromptCacheHook(Hook):
    name = "prompt_cache"

    async def __call__(self, ctx, nxt):
        req = dict(ctx.request)
        system = req.get("system")
        if isinstance(system, str):
            system = [{"type": "text", "text": system}]
        if system:
            blocks = []
            for b in system:
                b = dict(b)
                if b.pop("volatile", False):
                    blocks.append(b)       # bloque dinámico (perfil/memoria): fuera del prefijo estable
                else:
                    b["cache_control"] = {"type": "ephemeral"}
                    blocks.append(b)
            req["system"] = blocks
        if req.get("tools"):
            tools = [dict(t) for t in req["tools"]]
            tools[-1]["cache_control"] = {"type": "ephemeral"}
            req["tools"] = tools
        ctx.request = req
        return await nxt(ctx)


# ---------------------------------------------------------------- Retry + Fallback
class RetryFallbackHook(Hook):
    """Reintentos con backoff exponencial; Sonnet -> Haiku -> mensaje estático + ticket."""
    name = "retry_fallback"

    def __init__(self, model_smart: str, model_fast: str, attempts: int = 2, base_delay: float = 0.5,
                 storage=None, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.smart, self.fast = model_smart, model_fast
        self.attempts, self.base = attempts, base_delay
        self.storage = storage
        self.sleep = sleep

    async def __call__(self, ctx, nxt):
        first = ctx.request["model"]
        chain = [first] + ([self.fast] if first == self.smart and self.fast != first else [])
        last: Exception | None = None
        for model in chain:
            ctx.request = {**ctx.request, "model": model}
            for i in range(self.attempts):
                try:
                    resp = await nxt(ctx)
                    if model != first:
                        ctx.meta["fallback_model"] = model
                    return resp
                except LLMRequestError:
                    raise
                except LLMError as e:
                    last = e
                    log.warning("LLM %s fallo (status=%s, intento %d)", model, e.status_code, i + 1)
                    if e.status_code in (400, 401, 403, 404, 422):
                        break                      # no es transitorio: pasar al siguiente modelo/estático
                except Exception as e:  # noqa: BLE001
                    last = e
                    log.warning("LLM %s fallo (%s, intento %d)", model, type(e).__name__, i + 1)
                if i < self.attempts - 1:
                    # 429 (limite de la API) y 529 (sobrecarga) necesitan esperar segundos, no medio segundo.
                    congestion = isinstance(last, LLMError) and last.status_code in (429, 529)
                    await self.sleep(max(self.base * (2 ** i), 4.0 * (i + 1)) if congestion else self.base * (2 ** i))
        if ctx.fail_close:
            raise LLMError(f"modelo no disponible: {type(last).__name__}")
        tid = ""
        if self.storage:
            tk = await self.storage.open_ticket(ctx.run.usuario, "LLM no disponible (fallback estático)",
                                                ctx.run.trace_id)
            tid = f" Abrí el ticket {tk} para que el equipo lo revise."
        ctx.meta["static_fallback"] = True
        return static_response("Ahora mismo no puedo procesar tu consulta con el asistente." + tid +
                               " Mientras tanto, puedes explorar el catálogo de datos o intentarlo de nuevo en unos minutos.",
                               "static_fallback")


def default_hooks(deps) -> list[Hook]:
    s = deps.settings
    return [
        LoggingHook(),
        TokenBudgetHook(deps.policy.tokens_per_session, deps.budget),
        PIIMaskHook(deps.pii),
        SafetyGuardHook(deps.storage.audit),
        PromptCacheHook(),
        RetryFallbackHook(s.model_smart, s.model_fast, s.retry_attempts, s.retry_base_delay, deps.storage),
    ]
