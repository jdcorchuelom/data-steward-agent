import pytest
from conftest import make_deps

from steward_agents.costs import cost_usd
from steward_agents.hooks import (
    Hook,
    LoggingHook,
    ModelChain,
    PIIMaskHook,
    PromptCacheHook,
    RetryFallbackHook,
    SafetyGuardHook,
    TokenBudgetHook,
    static_response,
)
from steward_agents.llm import (
    LLMError,
    LLMRequestError,
    LLMResponse,
    Usage,
    validate_request,
)
from steward_agents.runctx import RunContext


def req(model="claude-sonnet-5-5", text="hola"):
    return {"model": model, "max_tokens": 50, "system": [{"type": "text", "text": "Rol: soporte"}],
            "messages": [{"role": "user", "content": text}]}


class Rec(Hook):
    def __init__(self, name, cut=False):
        self.name, self.cut = name, cut

    async def __call__(self, ctx, nxt):
        if self.cut:
            return static_response("cortado", "test")
        return await nxt(ctx)


class OkLLM:
    def __init__(self):
        self.calls = 0

    async def create(self, r):
        self.calls += 1
        return LLMResponse("end_turn", [{"type": "text", "text": "ok"}], Usage(10, 5), r["model"])


async def test_default_chain_order():
    d = make_deps()
    assert d.chain.names == ["logging", "token_budget", "pii_mask", "safety_guard", "prompt_cache", "retry_fallback"]


async def test_hooks_order_entry_top_down_exit_reverse():
    llm = OkLLM()
    chain = ModelChain([Rec("a"), Rec("b"), Rec("c")], llm)
    resp, ctx = await chain.call(req(), "x", RunContext("t", "u", "s"))
    assert ctx.trail == [">a", ">b", ">c", "<c", "<b", "<a"] and llm.calls == 1


async def test_early_cut_skips_model_and_inner_hooks():
    llm = OkLLM()
    chain = ModelChain([Rec("a"), Rec("b", cut=True), Rec("c")], llm)
    resp, ctx = await chain.call(req(), "x", RunContext("t", "u", "s"))
    assert resp.text == "cortado" and llm.calls == 0
    assert ctx.trail == [">a", ">b", "<b", "<a"]


async def test_token_budget_cuts_when_exhausted():
    llm, store = OkLLM(), {}
    chain = ModelChain([TokenBudgetHook(20, store)], llm)
    run = RunContext("t", "u", "s1")
    await chain.call(req(), "x", run)          # 15 tokens
    await chain.call(req(), "x", run)          # 30 acumulados
    r, _ = await chain.call(req(), "x", run)   # presupuesto agotado => corte temprano
    assert r.meta.get("cut") == "token_budget" and llm.calls == 2


async def test_safety_guard_blocks_unauthorized_promises():
    class Promise:
        async def create(self, r):
            return LLMResponse("end_turn", [{"type": "text", "text": "¡Listo! Ya tienes acceso, el owner va a aprobar seguro."}],
                               Usage(), r["model"])
    chain = ModelChain([SafetyGuardHook()], Promise())
    resp, ctx = await chain.call(req(), "acceso", RunContext("t", "u", "s"))
    assert "ya tienes acceso" not in resp.text.lower() and "pendiente" in resp.text.lower() or "aprobación" in resp.text
    assert ctx.meta["safety_blocked"]


@pytest.mark.parametrize("txt", ["el owner va a aprobar tu solicitud", "Tu acceso fue aprobado", "te garantizo que sale", "ya tiene acceso"])
async def test_safety_patterns(txt):
    from steward_agents.hooks import promesa_no_autorizada
    assert promesa_no_autorizada(txt)
    assert not promesa_no_autorizada("Tu solicitud queda pendiente de la decisión del owner.")


async def test_pii_mask_hook_masks_before_model():
    d = make_deps()
    seen = {}

    class Spy:
        async def create(self, r):
            seen["m"] = r["messages"][0]["content"]
            return LLMResponse("end_turn", [{"type": "text", "text": "tu correo es x@y.com"}], Usage(), r["model"])
    chain = ModelChain([PIIMaskHook(d.pii)], Spy())
    resp, _ = await chain.call(req(text="mi correo es ana@corp.com"), "x", RunContext("t", "u", "s"))
    assert "ana@" not in seen["m"] and "<EMAIL>" in seen["m"]
    assert "x@y.com" not in resp.text   # la salida también se enmascara


async def test_pii_block_mode_cuts():
    d = make_deps(pii_mode="block")
    llm = OkLLM()
    chain = ModelChain([PIIMaskHook(d.pii)], llm)
    resp, _ = await chain.call(req(text="tarjeta 4111111111111111"), "x", RunContext("t", "u", "s"))
    assert resp.meta["cut"] == "pii_block" and llm.calls == 0


async def test_prompt_cache_adds_cache_control():
    seen = {}

    class Spy:
        async def create(self, r):
            seen["r"] = r
            return LLMResponse("end_turn", [], Usage(), r["model"])
    tool = {"name": "t", "description": "d", "strict": True, "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}
    r = req()
    r["system"] = [{"type": "text", "text": "estable"}, {"type": "text", "text": "dinamico", "volatile": True}]
    r["tools"] = [tool, dict(tool, name="t2")]
    await ModelChain([PromptCacheHook()], Spy()).call(r, "x", RunContext("t", "u", "s"))
    s = seen["r"]
    assert s["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in s["system"][1] and "volatile" not in s["system"][1]
    assert s["tools"][-1]["cache_control"] == {"type": "ephemeral"} and "cache_control" not in s["tools"][0]
    validate_request(s)


async def test_retry_then_fallback_to_haiku_then_static_ticket():
    sleeps = []

    async def fake_sleep(x):
        sleeps.append(x)

    class Flaky:
        def __init__(self, fail_models):
            self.fail, self.models = fail_models, []

        async def create(self, r):
            self.models.append(r["model"])
            if r["model"] in self.fail:
                raise LLMError("x", 529)
            return LLMResponse("end_turn", [{"type": "text", "text": "ok " + r["model"]}], Usage(), r["model"])

    d = make_deps()
    def mk(llm):
        return ModelChain([RetryFallbackHook("claude-sonnet-5-5", "claude-haiku-5-5", 3, 0.5, d.storage, fake_sleep)], llm)
    llm = Flaky({"claude-sonnet-5-5"})
    resp, ctx = await mk(llm).call(req(), "acceso", RunContext("t", "valeria", "s"))
    assert resp.text == "ok claude-haiku-5-5" and llm.models == ["claude-sonnet-5-5"] * 3 + ["claude-haiku-5-5"]
    assert sleeps[:2] == [4.0, 8.0]            # 529/429: espera de segundos (congestión de la API)
    llm2 = Flaky({"claude-sonnet-5-5", "claude-haiku-5-5"})
    resp, ctx = await mk(llm2).call(req(), "acceso", RunContext("t", "valeria", "s"))
    assert ctx.meta["static_fallback"] and "TKT-" in resp.text and d.storage.tickets
    with pytest.raises(LLMError):               # fail_close: nunca texto estático
        await mk(Flaky({"claude-sonnet-5-5", "claude-haiku-5-5"})).call(req(), "g", RunContext("t", "u", "s"), fail_close=True)


async def test_logging_hook_accumulates_cost():
    run = RunContext("t", "u", "s")
    await ModelChain([LoggingHook()], OkLLM()).call(req(), "x", run)
    assert run.cost == cost_usd("claude-sonnet-5-5", 10, 5) and run.tokens == 15


def test_forbidden_request_params():
    base = req()
    for k, v in [("temperature", 0), ("top_p", 1), ("top_k", 5)]:
        with pytest.raises(LLMRequestError):
            validate_request({**base, k: v})
    with pytest.raises(LLMRequestError):
        validate_request({**base, "tool_choice": {"type": "any"}})
    with pytest.raises(LLMRequestError):
        validate_request({**base, "tool_choice": {"type": "tool", "name": "x"}})
    with pytest.raises(LLMRequestError):
        validate_request({**base, "thinking": {"type": "disabled"}})
    validate_request({**base, "tool_choice": {"type": "auto"}})


def test_cost_computation():
    # Sonnet: 1000 in, 500 out, 2000 cache read
    assert cost_usd("claude-sonnet-5-5", 1000, 500, 2000) == pytest.approx((1000 * 2 + 500 * 10 + 2000 * 0.10) / 1e6)
    assert cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.60)
