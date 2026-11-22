"""Wrapper del cliente de Anthropic con interfaz mínima y normalizada.

Reglas de la API vigente que se hacen cumplir aquí (`validate_request`):
sin temperature/top_p/top_k, sin tool_choice forzado (any/tool), sin thinking disabled.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

FORBIDDEN_PARAMS = ("temperature", "top_p", "top_k")


class LLMError(Exception):
    """Error de transporte/servicio del LLM. `status_code` permite distinguir 4xx (no reintentar)."""

    def __init__(self, msg: str, status_code: int | None = None):
        super().__init__(msg)
        self.status_code = status_code


class LLMRequestError(LLMError):
    """Petición inválida según las reglas del proyecto (bug del llamador)."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def total(self) -> int:
        return (self.input_tokens + self.output_tokens
                + self.cache_read_input_tokens + self.cache_creation_input_tokens)


@dataclass
class LLMResponse:
    stop_reason: str
    content: list[dict[str, Any]]
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    @property
    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]


class LLMClient(Protocol):
    async def create(self, request: dict[str, Any]) -> LLMResponse: ...


def validate_request(req: dict[str, Any]) -> None:
    for p in FORBIDDEN_PARAMS:
        if p in req:
            raise LLMRequestError(f"parametro prohibido en la API: {p}")
    tc = req.get("tool_choice")
    if tc and tc.get("type") in ("any", "tool"):
        raise LLMRequestError("tool_choice forzado no permitido (usar auto)")
    th = req.get("thinking")
    if th and th.get("type") == "disabled":
        raise LLMRequestError("thinking disabled no permitido en Sonnet 5.5")
    for t in req.get("tools") or []:
        if t.get("strict") is not True:
            raise LLMRequestError(f"tool {t.get('name')} sin strict:true")
        if t.get("input_schema", {}).get("additionalProperties") is not False:
            raise LLMRequestError(f"tool {t.get('name')} sin additionalProperties:false")


def _block_to_dict(b: Any) -> dict[str, Any]:
    t = getattr(b, "type", None)
    if t == "text":
        return {"type": "text", "text": b.text}
    if t == "tool_use":
        return {"type": "tool_use", "id": b.id, "name": b.name, "input": dict(b.input)}
    return b.model_dump(exclude_none=True)


class AnthropicLLM:
    """Cliente real. Sin reintentos internos (los hace el hook Retry+Fallback)."""

    def __init__(self, api_key: str, tracing: bool = False):
        import anthropic

        client = anthropic.AsyncAnthropic(api_key=api_key or None, max_retries=0)
        if tracing:
            try:
                from langsmith.wrappers import wrap_anthropic

                client = wrap_anthropic(client)
            except Exception:  # pragma: no cover
                pass
        self._client = client

    async def create(self, request: dict[str, Any]) -> LLMResponse:
        import anthropic

        validate_request(request)
        try:
            msg = await self._client.messages.create(**request)
        except anthropic.APIStatusError as e:
            raise LLMError(str(e), status_code=e.status_code) from e
        except anthropic.APIError as e:
            raise LLMError(str(e)) from e
        u = msg.usage
        usage = Usage(
            input_tokens=getattr(u, "input_tokens", 0) or 0,
            output_tokens=getattr(u, "output_tokens", 0) or 0,
            cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )
        return LLMResponse(stop_reason=msg.stop_reason or "end_turn",
                           content=[_block_to_dict(b) for b in msg.content],
                           usage=usage, model=msg.model)


def make_llm(settings) -> LLMClient:
    if settings.fake:
        from .fake_llm import FakeLLM

        return FakeLLM()
    return AnthropicLLM(settings.anthropic_api_key, tracing=settings.tracing)
