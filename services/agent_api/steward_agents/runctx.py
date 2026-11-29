"""Contexto de ejecución por turno (no se persiste en el checkpointer)."""
from __future__ import annotations

import contextvars
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from .costs import cost_usd
from .llm import Usage


@dataclass
class RunContext:
    trace_id: str
    usuario: str
    session_id: str
    paises: list[str] = field(default_factory=list)
    emit: Callable[[dict], Awaitable[None]] | None = None
    agente: str = ""
    confirm_turn: bool = False               # el usuario confirmó este turno y había pendiente
    pending: dict | None = None              # pendiente de confirmación vigente al inicio del turno
    new_pending: dict | None = None          # pendiente generado en este turno
    clear_pending: bool = False
    solicitud_id: str | None = None
    tool_calls: int = 0
    seen_tables: set[str] = field(default_factory=set)
    signals: set[str] = field(default_factory=set)
    guardrail: dict[str, Any] = field(default_factory=lambda: {"layer": None, "blocked": False})
    tokens: int = 0
    cost: float = 0.0
    by_model: dict[str, float] = field(default_factory=dict)

    async def send(self, ev: dict) -> None:
        if self.emit:
            await self.emit(ev)

    def add_usage(self, model: str, u: Usage) -> float:
        c = cost_usd(model, u.input_tokens, u.output_tokens, u.cache_read_input_tokens, u.cache_creation_input_tokens)
        self.cost += c
        self.tokens += u.total()
        self.by_model[model] = self.by_model.get(model, 0.0) + c
        return c


current_run: contextvars.ContextVar[RunContext | None] = contextvars.ContextVar("current_run", default=None)


def get_run() -> RunContext:
    r = current_run.get()
    if r is None:
        r = RunContext(trace_id="no-trace", usuario="anon", session_id="none")
    return r
