"""State store: Postgres (psycopg 3, db/schema.sql tables) or in-memory.

Rows are plain dicts shaped like the schema columns. Timestamps are timezone-aware datetimes.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Any


def utcnow() -> datetime:
    return datetime.now(UTC)


def sha256_args(args: dict[str, Any]) -> str:
    """sha256 of the canonical JSON of the arguments (the raw text is never stored)."""
    canon = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


class Store(ABC):
    @abstractmethod
    def crear_solicitud(self, row: dict[str, Any]) -> str: ...
    @abstractmethod
    def get_solicitud(self, id_: str) -> dict[str, Any] | None: ...
    @abstractmethod
    def update_solicitud(self, id_: str, **fields: Any) -> None: ...
    @abstractmethod
    def listar_solicitudes(
        self, usuario: str | None = None, estado: str | None = None, owner: str | None = None
    ) -> list[dict[str, Any]]: ...
    @abstractmethod
    def vencidas(self, now: datetime) -> list[dict[str, Any]]: ...
    @abstractmethod
    def crear_propuesta(self, row: dict[str, Any]) -> str: ...
    @abstractmethod
    def get_propuesta(self, id_: str) -> dict[str, Any] | None: ...
    @abstractmethod
    def update_propuesta(self, id_: str, **fields: Any) -> None: ...
    @abstractmethod
    def listar_propuestas(self, estado: str | None = None) -> list[dict[str, Any]]: ...
    @abstractmethod
    def audit(
        self,
        evento: str,
        usuario: str | None,
        sha256: str | None,
        detalle: dict[str, Any] | None = None,
        trace_id: str | None = None,
        guardrail_layer: str | None = None,
    ) -> None: ...
    @abstractmethod
    def consultas_tabla(self, tabla: str) -> list[dict[str, Any]]:
        """Consultas de Athena medidas sobre una tabla (evento 'athena'), de la mas reciente a la mas antigua."""

    @abstractmethod
    def listar_auditoria(self, evento: str | None = None) -> list[dict[str, Any]]: ...


class MemoryStore(Store):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.solicitudes: dict[str, dict[str, Any]] = {}
        self.propuestas: dict[str, dict[str, Any]] = {}
        self.auditoria: list[dict[str, Any]] = []

    def crear_solicitud(self, row: dict[str, Any]) -> str:
        with self._lock:
            id_ = row.get("id") or str(uuid.uuid4())
            r = {
                "id": id_,
                "filtro_pais": None,
                "columnas_excluidas": [],
                "proposito": None,
                "regla_citada": None,
                "aprobado_por": None,
                "comentario_owner": None,
                "filtro_creado": None,
                "creado_en": utcnow(),
                "decidido_en": None,
                "expira_en": None,
                "trace_id": None,
            }
            r.update(row)
            r["id"] = id_
            self.solicitudes[id_] = r
            return id_

    def get_solicitud(self, id_: str) -> dict[str, Any] | None:
        r = self.solicitudes.get(str(id_))
        return dict(r) if r else None

    def update_solicitud(self, id_: str, **fields: Any) -> None:
        with self._lock:
            self.solicitudes[str(id_)].update(fields)

    def listar_solicitudes(self, usuario=None, estado=None, owner=None):
        return [
            dict(r)
            for r in self.solicitudes.values()
            if (usuario is None or r["usuario"] == usuario)
            and (estado is None or r["estado"] == estado)
            and (owner is None or r["owner"] == owner)
        ]

    def vencidas(self, now: datetime) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.solicitudes.values()
            if r["estado"] == "ejecutada" and r.get("expira_en") and r["expira_en"] <= now
        ]

    def crear_propuesta(self, row: dict[str, Any]) -> str:
        with self._lock:
            id_ = row.get("id") or str(uuid.uuid4())
            r = {"id": id_, "revisado_por": None, "creado_en": utcnow(), "revisado_en": None, "trace_id": None}
            r.update(row)
            r["id"] = id_
            self.propuestas[id_] = r
            return id_

    def get_propuesta(self, id_: str) -> dict[str, Any] | None:
        r = self.propuestas.get(str(id_))
        return dict(r) if r else None

    def update_propuesta(self, id_: str, **fields: Any) -> None:
        with self._lock:
            self.propuestas[str(id_)].update(fields)

    def listar_propuestas(self, estado=None):
        return [dict(r) for r in self.propuestas.values() if estado is None or r["estado"] == estado]

    def audit(self, evento, usuario, sha256, detalle=None, trace_id=None, guardrail_layer=None):
        with self._lock:
            self.auditoria.append(
                {
                    "ts": utcnow(),
                    "trace_id": trace_id,
                    "usuario": usuario,
                    "evento": evento,
                    "sha256": sha256,
                    "guardrail_layer": guardrail_layer,
                    "detalle": detalle or {},
                }
            )

    def listar_auditoria(self, evento=None):
        return [dict(a) for a in self.auditoria if evento is None or a["evento"] == evento]

    def consultas_tabla(self, tabla):
        return [a for a in reversed(self.listar_auditoria("athena")) if a["detalle"].get("tabla") == tabla]


_SOL_COLS = ["usuario", "tablas", "filtro_pais", "columnas_excluidas", "plazo_dias", "proposito", "estado", "regla_citada", "owner", "aprobado_por", "comentario_owner", "filtro_creado", "decidido_en", "expira_en", "trace_id"]
_PROP_COLS = ["tabla", "columna", "pii", "fin_sensible", "confianza", "justificacion", "estado", "revisado_por", "revisado_en", "trace_id"]


class PgStore(Store):
    """Postgres via psycopg 3. One short-lived connection per operation (Neon pooler friendly)."""

    def __init__(self, dsn: str):
        import psycopg  # noqa: F401  (fail early if missing)

        self.dsn = dsn

    def _conn(self):
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.dsn, row_factory=dict_row, autocommit=True)

    @staticmethod
    def _json(v: Any):
        from psycopg.types.json import Jsonb

        return Jsonb(v)

    def _prep(self, fields: dict[str, Any]) -> dict[str, Any]:
        out = {}
        for k, v in fields.items():
            out[k] = self._json(v) if k in ("tablas", "columnas_excluidas", "detalle") else v
        return out

    def _insert(self, table: str, allowed: list[str], row: dict[str, Any]) -> str:
        data = self._prep({k: v for k, v in row.items() if k in allowed})
        cols = list(data)
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('%(' + c + ')s' for c in cols)}) "
            "RETURNING id::text AS id"
        )
        with self._conn() as c:
            return c.execute(sql, data).fetchone()["id"]

    def _update(self, table: str, allowed: list[str], id_: str, fields: dict[str, Any]) -> None:
        data = self._prep({k: v for k, v in fields.items() if k in allowed})
        if not data:
            return
        sets = ", ".join(f"{k} = %({k})s" for k in data)
        data["_id"] = id_
        with self._conn() as c:
            c.execute(f"UPDATE {table} SET {sets} WHERE id = %(_id)s::uuid", data)

    def crear_solicitud(self, row):
        return self._insert("solicitudes", _SOL_COLS, row)

    def get_solicitud(self, id_):
        try:
            uuid.UUID(str(id_))
        except ValueError:
            return None
        with self._conn() as c:
            r = c.execute("SELECT *, id::text AS id FROM solicitudes WHERE id = %s::uuid", (str(id_),)).fetchone()
        return r

    def update_solicitud(self, id_, **fields):
        self._update("solicitudes", _SOL_COLS, id_, fields)

    def listar_solicitudes(self, usuario=None, estado=None, owner=None):
        where, params = [], {}
        for k, v in (("usuario", usuario), ("estado", estado), ("owner", owner)):
            if v is not None:
                where.append(f"{k} = %({k})s")
                params[k] = v
        sql = "SELECT *, id::text AS id FROM solicitudes" + (" WHERE " + " AND ".join(where) if where else "")
        with self._conn() as c:
            return list(c.execute(sql + " ORDER BY creado_en", params).fetchall())

    def vencidas(self, now):
        with self._conn() as c:
            return list(
                c.execute(
                    "SELECT *, id::text AS id FROM solicitudes WHERE estado = 'ejecutada' AND expira_en <= %s",
                    (now,),
                ).fetchall()
            )

    def crear_propuesta(self, row):
        return self._insert("propuestas_tags", _PROP_COLS, row)

    def get_propuesta(self, id_):
        try:
            uuid.UUID(str(id_))
        except ValueError:
            return None
        with self._conn() as c:
            return c.execute(
                "SELECT *, id::text AS id FROM propuestas_tags WHERE id = %s::uuid", (str(id_),)
            ).fetchone()

    def update_propuesta(self, id_, **fields):
        self._update("propuestas_tags", _PROP_COLS, id_, fields)

    def listar_propuestas(self, estado=None):
        with self._conn() as c:
            if estado:
                return list(
                    c.execute(
                        "SELECT *, id::text AS id FROM propuestas_tags WHERE estado = %s ORDER BY creado_en",
                        (estado,),
                    ).fetchall()
                )
            return list(c.execute("SELECT *, id::text AS id FROM propuestas_tags ORDER BY creado_en").fetchall())

    def audit(self, evento, usuario, sha256, detalle=None, trace_id=None, guardrail_layer=None):
        with self._conn() as c:
            c.execute(
                "INSERT INTO auditoria (trace_id, usuario, evento, sha256, guardrail_layer, detalle) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (trace_id, usuario, evento, sha256, guardrail_layer, self._json(detalle or {})),
            )

    def listar_auditoria(self, evento=None):
        with self._conn() as c:
            if evento:
                return list(c.execute("SELECT * FROM auditoria WHERE evento = %s ORDER BY id", (evento,)).fetchall())
            return list(c.execute("SELECT * FROM auditoria ORDER BY id").fetchall())

    def consultas_tabla(self, tabla):
        with self._conn() as c:
            return list(c.execute(
                "SELECT ts, usuario, detalle FROM auditoria WHERE evento = 'athena' AND detalle->>'tabla' = %s "
                "ORDER BY id DESC", (tabla,)).fetchall())


def crear_store(database_url: str | None) -> Store:
    return PgStore(database_url) if database_url else MemoryStore()
