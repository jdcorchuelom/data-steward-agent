"""Search for buscar_datasets.

- QdrantBuscador: hybrid search in collection `catalogo`
    dense  = fastembed "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2" (384-d, multilingual,
             ~220 MB ONNX, available in fastembed; good for Spanish)
    sparse = fastembed "Qdrant/bm25" (IDF modifier on the server)
    fusion = Reciprocal Rank Fusion (RRF) via Query API prefetch.
- BM25Buscador: tiny in-memory BM25 fallback (no network, no model download) used when QDRANT_URL is unset.

Documents: one per table and one per column; results are aggregated per table (best score).
"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from abc import ABC, abstractmethod
from collections import Counter
from typing import Any

from .catalog import Catalog
from .config import Settings

_STOP = set(
    ["de", "la", "el", "los", "las", "un", "una", "y", "o", "en", "para", "por", "con", "del", "al", "que", "se", "es", "son", "a", "su", "sus", "mi", "mis", "lo", "como", "mas", "hay", "quiero", "necesito", "dame", "datos", "tabla", "tablas", "acceso"]
)


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def tokenizar(text: str) -> list[str]:
    toks = re.split(r"[^a-z0-9]+", _fold(text.lower()))
    out = []
    for t in toks:
        if not t or t in _STOP:
            continue
        if len(t) > 4 and t.endswith("es"):
            t = t[:-2]
        elif len(t) > 3 and t.endswith("s"):
            t = t[:-1]
        out.append(t)
    return out


def construir_documentos(catalog: Catalog) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for t in catalog.tables():
        base = {
            "tabla": t.fqn,
            "descripcion": t.descripcion,
            "capa": t.capa,
            "dominio": t.dominio,
            "pais": t.pais,
            "owner": t.owner,
            "paises": t.paises(),
        }
        cols = ", ".join(c["name"] for c in t.columns)
        docs.append(
            {
                "id": _pid(f"{t.fqn}"),
                "text": f"{t.database} {t.name} {t.descripcion} capa {t.capa} dominio {t.dominio} "
                f"pais {t.pais} columnas: {cols}",
                "payload": {**base, "kind": "tabla", "columna": None},
            }
        )
        for c in t.columns:
            docs.append(
                {
                    "id": _pid(f"{t.fqn}#{c['name']}"),
                    "text": f"{t.name} {c['name']} {c.get('descripcion', '')} ({t.descripcion})",
                    "payload": {**base, "kind": "columna", "columna": c["name"]},
                }
            )
    return docs


def _pid(key: str) -> int:
    return int(hashlib.md5(key.encode()).hexdigest()[:15], 16)


def _pais_ok(payload: dict[str, Any], pais: str | None) -> bool:
    return not pais or pais.upper() in payload.get("paises", [])


def _agregar(hits: list[tuple[dict[str, Any], float]], limite: int) -> list[dict[str, Any]]:
    best: dict[str, tuple[dict[str, Any], float]] = {}
    for payload, score in hits:
        cur = best.get(payload["tabla"])
        if cur is None or score > cur[1]:
            best[payload["tabla"]] = (payload, score)
    ranked = sorted(best.values(), key=lambda x: -x[1])[:limite]
    return [
        {
            "tabla": p["tabla"],
            "descripcion": p["descripcion"],
            "capa": p["capa"],
            "dominio": p["dominio"],
            "pais": p["pais"],
            "owner": p["owner"],
            "score": round(float(s), 4),
        }
        for p, s in ranked
    ]


class Buscador(ABC):
    @abstractmethod
    def indexar(self, catalog: Catalog) -> int: ...
    @abstractmethod
    def buscar(self, texto: str, pais: str | None, limite: int) -> list[dict[str, Any]]: ...


class BM25Buscador(Buscador):
    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs: list[dict[str, Any]] = []
        self._tf: list[Counter[str]] = []
        self._len: list[int] = []
        self._df: Counter[str] = Counter()
        self._avg = 0.0

    def indexar(self, catalog: Catalog) -> int:
        self.docs = construir_documentos(catalog)
        self._tf = [Counter(tokenizar(d["text"])) for d in self.docs]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._df = Counter(t for tf in self._tf for t in tf)
        self._avg = (sum(self._len) / len(self._len)) if self._len else 0.0
        return len(self.docs)

    def _score(self, q: list[str], i: int) -> float:
        n = len(self.docs)
        s = 0.0
        for t in q:
            f = self._tf[i].get(t, 0)
            if not f:
                continue
            idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
            s += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self._len[i] / (self._avg or 1)))
        return s

    def buscar(self, texto: str, pais: str | None, limite: int) -> list[dict[str, Any]]:
        q = tokenizar(texto)
        hits = []
        for i, d in enumerate(self.docs):
            if not _pais_ok(d["payload"], pais):
                continue
            s = self._score(q, i)
            if s > 0:
                hits.append((d["payload"], s))
        return _agregar(hits, limite)


class QdrantBuscador(Buscador):
    def __init__(self, settings: Settings, client: Any = None, dense: Any = None, sparse: Any = None):
        from qdrant_client import QdrantClient

        self.s = settings
        self.collection = settings.qdrant_collection
        self.client = client or QdrantClient(url=settings.qdrant_url, api_key=settings.qdrant_api_key)
        self._dense = dense
        self._sparse = sparse

    # models are loaded lazily (first use downloads them from the Hugging Face hub)
    def _dense_model(self):
        if self._dense is None:
            from fastembed import TextEmbedding

            self._dense = TextEmbedding(model_name=self.s.dense_model)
        return self._dense

    def _sparse_model(self):
        if self._sparse is None:
            from fastembed import SparseTextEmbedding

            try:
                self._sparse = SparseTextEmbedding(model_name=self.s.sparse_model, language="spanish")
            except TypeError:
                self._sparse = SparseTextEmbedding(model_name=self.s.sparse_model)
        return self._sparse

    def _ensure_collection(self, dim: int) -> None:
        from qdrant_client import models as qm

        if self.client.collection_exists(self.collection):
            self.client.delete_collection(self.collection)
        self.client.create_collection(
            collection_name=self.collection,
            vectors_config={"dense": qm.VectorParams(size=dim, distance=qm.Distance.COSINE)},
            sparse_vectors_config={"bm25": qm.SparseVectorParams(modifier=qm.Modifier.IDF)},
        )
        self.client.create_payload_index(self.collection, "paises", qm.PayloadSchemaType.KEYWORD)

    def indexar(self, catalog: Catalog) -> int:
        from qdrant_client import models as qm

        docs = construir_documentos(catalog)
        texts = [d["text"] for d in docs]
        dense = [list(map(float, v)) for v in self._dense_model().embed(texts)]
        sparse = list(self._sparse_model().embed(texts))
        self._ensure_collection(len(dense[0]))
        points = [
            qm.PointStruct(
                id=d["id"],
                vector={
                    "dense": dense[i],
                    "bm25": qm.SparseVector(
                        indices=sparse[i].indices.tolist(), values=sparse[i].values.tolist()
                    ),
                },
                payload=d["payload"],
            )
            for i, d in enumerate(docs)
        ]
        for i in range(0, len(points), 128):
            self.client.upsert(self.collection, points=points[i : i + 128])
        return len(points)

    def buscar(self, texto: str, pais: str | None, limite: int) -> list[dict[str, Any]]:
        from qdrant_client import models as qm

        dq = list(map(float, next(iter(self._dense_model().query_embed(texto)))))
        sq = next(iter(self._sparse_model().query_embed(texto)))
        flt = None
        if pais:
            flt = qm.Filter(must=[qm.FieldCondition(key="paises", match=qm.MatchValue(value=pais.upper()))])
        res = self.client.query_points(
            self.collection,
            prefetch=[
                qm.Prefetch(query=dq, using="dense", limit=30, filter=flt),
                qm.Prefetch(
                    query=qm.SparseVector(indices=sq.indices.tolist(), values=sq.values.tolist()),
                    using="bm25",
                    limit=30,
                    filter=flt,
                ),
            ],
            query=qm.FusionQuery(fusion=qm.Fusion.RRF),
            limit=max(limite * 6, 20),
            with_payload=True,
        )
        return _agregar([(p.payload, p.score) for p in res.points], limite)


def crear_buscador(settings: Settings, catalog: Catalog) -> Buscador:
    """Qdrant when QDRANT_URL is set (and reachable libs installed), in-memory BM25 otherwise."""
    if settings.qdrant_url:
        try:
            return QdrantBuscador(settings)
        except ImportError:
            pass
    b = BM25Buscador()
    b.indexar(catalog)
    return b
