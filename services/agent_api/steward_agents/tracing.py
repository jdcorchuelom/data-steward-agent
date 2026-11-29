"""Observabilidad con LangSmith. Todo es no-op si LANGSMITH_TRACING != "true" (no se importa langsmith)."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import os
from collections.abc import Callable
from typing import Any


def tracing_on() -> bool:
    return os.environ.get("LANGSMITH_TRACING", "").lower() == "true"


def pseudonym(user: str, salt: str = "steward") -> str:
    return hashlib.sha256(f"{salt}:{user}".encode()).hexdigest()[:12]


def traced(name: str, run_type: str = "chain") -> Callable:
    """Decorador `traceable` condicional (se decide en cada llamada)."""
    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(*a, **kw):
            if not tracing_on():
                return await fn(*a, **kw)
            from langsmith import traceable

            # privacidad: el span no registra entradas ni salidas (solo nombre, latencia y metadata)
            return await traceable(name=name, run_type=run_type, process_inputs=lambda _i: {},
                                   process_outputs=lambda _o: {})(fn)(*a, **kw)
        return wrapper
    return deco


def tag_current(metadata: dict[str, Any], tags: list[str] | None = None) -> None:
    if not tracing_on():
        return
    try:
        from langsmith.run_helpers import get_current_run_tree

        rt = get_current_run_tree()
        if rt is not None:
            rt.metadata.update({k: v for k, v in metadata.items() if v is not None})
            for t in tags or []:
                rt.add_tags(t) if hasattr(rt, "add_tags") else None
    except Exception:  # noqa: BLE001  (la observabilidad nunca rompe el turno)
        pass


@contextlib.asynccontextmanager
async def root_trace(settings, trace_id: str, metadata: dict[str, Any], tags: list[str]):
    """Traza raíz del turno con id = trace_id. Cede el RunTree (o None si el tracing está apagado)."""
    if not tracing_on():
        yield None
        return
    try:
        import langsmith

        cm = langsmith.trace("steward_chat", run_type="chain", run_id=trace_id, project_name=settings.langsmith_project,
                             metadata=metadata, tags=tags)
        rt = await cm.__aenter__()
    except Exception:  # noqa: BLE001
        yield None
        return
    try:
        yield rt
    except BaseException as e:
        await cm.__aexit__(type(e), e, e.__traceback__)
        raise
    else:
        await cm.__aexit__(None, None, None)


def set_meta(rt, **meta: Any) -> None:
    if rt is not None:
        try:
            rt.metadata.update({k: v for k, v in meta.items() if v is not None})
        except Exception:  # noqa: BLE001
            pass
