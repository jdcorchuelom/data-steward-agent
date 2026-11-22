import json
import os

os.environ["LLM_MODE"] = "fake"
os.environ.pop("LANGSMITH_TRACING", None)
os.environ.pop("DATABASE_URL", None)
os.environ.pop("MCP_URL", None)
os.environ.pop("AGENT_API_TOKEN", None)

import httpx
import pytest

from steward_agents.app import create_app
from steward_agents.config import Settings
from steward_agents.deps import build_deps
from steward_agents.fake_mcp import FakeMCP
from steward_agents.storage import MemoryStorage


def make_deps(**kw):
    s = Settings(llm_mode="fake", retry_base_delay=0.0, pii_mode=kw.pop("pii_mode", "mask"))
    mcp = kw.pop("mcp", None) or FakeMCP(skills_dir=s.skills_dir)
    st = MemoryStorage()
    return build_deps(s, mcp=mcp, storage=st, **kw)


@pytest.fixture
def deps():
    return make_deps()


@pytest.fixture
def mcp(deps):
    return deps.mcp


@pytest.fixture
def client(deps):
    app = create_app(deps)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def parse_sse(text: str) -> list[dict]:
    evs = []
    for block in text.strip().split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                evs.append(json.loads(line[6:]))
    return evs


async def chat(client, user, session, msg, token=None):
    h = {"X-Steward-User": user}
    if token:
        h["X-Service-Token"] = token
    r = await client.post("/v1/chat", json={"session_id": session, "usuario": user, "mensaje": msg}, headers=h)
    assert r.status_code == 200, r.text
    return parse_sse(r.text)
