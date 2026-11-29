"""QdrantBuscador against qdrant-client's local in-memory mode with stub embedders (offline).
Validates collection schema, hybrid prefetch + RRF fusion and payload filtering; the real
fastembed models are only downloaded in production (or with RUN_EMBED_TESTS=1)."""
from __future__ import annotations

import hashlib
import os
import re
from types import SimpleNamespace

import pytest

# Dependencias opcionales (extra de busqueda vectorial): sin ellas el modulo se omite.
np = pytest.importorskip("numpy")
qdrant_client = pytest.importorskip("qdrant_client")

from steward_mcp.search import QdrantBuscador, tokenizar  # noqa: E402 (tras importorskip)

DIM = 64


def _h(tok: str, mod: int) -> int:
    return int(hashlib.md5(tok.encode()).hexdigest(), 16) % mod


class StubDense:
    def _vec(self, text):
        v = np.zeros(DIM, dtype=np.float32)
        for t in tokenizar(text):
            v[_h(t, DIM)] += 1.0
        n = np.linalg.norm(v) or 1.0
        return v / n

    def embed(self, texts):
        return (self._vec(t) for t in texts)

    def query_embed(self, text):
        return iter([self._vec(text)])


class StubSparse:
    def _sv(self, text):
        d: dict[int, float] = {}
        for t in tokenizar(text):
            d[_h(t, 5000)] = d.get(_h(t, 5000), 0.0) + 1.0
        idx = sorted(d)
        return SimpleNamespace(indices=np.array(idx), values=np.array([d[i] for i in idx], dtype=np.float32))

    def embed(self, texts):
        return (self._sv(t) for t in texts)

    def query_embed(self, text):
        return iter([self._sv(text)])


@pytest.fixture()
def buscador(settings, catalog):
    from qdrant_client import QdrantClient

    b = QdrantBuscador(settings, client=QdrantClient(":memory:"), dense=StubDense(), sparse=StubSparse())
    n = b.indexar(catalog)
    assert n > 0
    return b


def test_hybrid_rrf_finds_table(buscador):
    r = buscador.buscar("cartera de credito mensual de Panama", None, 3)
    assert r[0]["tabla"] == "gold_riesgo.cartera_mensual_pa"
    assert {"tabla", "descripcion", "capa", "dominio", "pais", "owner", "score"} <= set(r[0])


def test_country_filter(buscador):
    r = buscador.buscar("cartera de credito", "PE", 5)
    assert r and all(x["tabla"] != "gold_riesgo.cartera_mensual_pa" for x in r)


def test_reindex_is_idempotent(buscador, catalog):
    assert buscador.indexar(catalog) == buscador.indexar(catalog)


@pytest.mark.skipif(os.environ.get("RUN_EMBED_TESTS") != "1", reason="downloads ~220MB of models")
def test_real_models(settings, catalog):
    from qdrant_client import QdrantClient

    b = QdrantBuscador(settings, client=QdrantClient(":memory:"))
    b.indexar(catalog)
    assert b.buscar("tarjetas de credito", None, 3)
    assert re.match(r".+", b.buscar("customers in spain", None, 1)[0]["tabla"])
