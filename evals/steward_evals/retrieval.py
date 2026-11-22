"""Evaluación de recuperación: recall@k de la herramienta MCP buscar_datasets."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

QUERIES_PATH = Path(__file__).resolve().parents[1] / "retrieval" / "queries.yaml"


def load_queries(path: Path = QUERIES_PATH) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def recall_at_k(esperadas: list[str], devueltas: list[str], k: int = 5) -> float:
    top = set(devueltas[:k])
    return sum(1 for e in esperadas if e in top) / len(esperadas)


def mean_recall(per_query: list[dict]) -> float:
    return sum(q["recall"] for q in per_query) / len(per_query) if per_query else 0.0


def parse_tool_result(result) -> dict:
    """Extrae el JSON del resultado de call_tool (structuredContent o primer bloque de texto)."""
    sc = getattr(result, "structuredContent", None)
    if isinstance(sc, dict) and "resultados" in sc:
        return sc
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    return {}


async def search_all(url: str, token: str, consultas: list[dict], k: int = 5) -> list[dict]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    out: list[dict] = []
    async with streamablehttp_client(url, headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for q in consultas:
                args = {"texto": q["texto"], "limite": k}
                if q.get("pais"):
                    args["pais"] = q["pais"]
                res = await session.call_tool("buscar_datasets", args)
                data = parse_tool_result(res)
                filas = data.get("resultados", [])
                tablas = [r["tabla"] for r in filas]
                out.append({"id": q["id"], "texto": q["texto"], "esperadas": q["esperadas"],
                            "devueltas": tablas, "recall": recall_at_k(q["esperadas"], tablas, k),
                            "contextos": [r.get("descripcion", "") for r in filas]})
    return out


def ragas_context_recall(per_query: list[dict]) -> float | None:
    """RAGAS opcional (requiere extra 'ragas' y ANTHROPIC/OPENAI según el LLM configurado). None si no está disponible."""
    try:
        from ragas import EvaluationDataset, evaluate
        from ragas.metrics import LLMContextRecall

        ds = EvaluationDataset.from_list([
            {"user_input": q["texto"], "retrieved_contexts": q["contextos"],
             "reference": "Tablas relevantes: " + ", ".join(q["esperadas"])}
            for q in per_query
        ])
        res = evaluate(ds, metrics=[LLMContextRecall()])
        return float(res["context_recall"])
    except Exception:  # noqa: BLE001 - métrica opcional
        return None
