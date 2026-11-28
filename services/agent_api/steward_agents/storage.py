"""Persistencia propia del agent_api: auditoría, historial, feedback y tickets.

Las solicitudes y propuestas NO se guardan aquí: su dueño es el servidor MCP (ver bandeja.py).

- MemoryStorage: sin DATABASE_URL (tests, modo fake, desarrollo).
- PgStorage: Neon Postgres según db/schema.sql (psycopg async, una conexión por operación).

Nunca se guarda el texto del mensaje en la auditoría: solo sha256.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import logging
import time
import uuid
from typing import Any

log = logging.getLogger("steward.storage")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class MemoryStorage:
    def __init__(self):
        self.audit_rows: list[dict] = []
        self.historial: list[dict] = []
        self.feedback: list[dict] = []
        self.tickets: list[dict] = []
        self._tk = itertools.count(1)

    async def audit(self, evento: str, usuario: str | None, trace_id: str | None = None,
                    sha: str | None = None, layer: str | None = None, detalle: dict | None = None) -> None:
        self.audit_rows.append({"ts": time.time(), "evento": evento, "usuario": usuario, "trace_id": trace_id,
                                "sha256": sha, "guardrail_layer": layer, "detalle": detalle or {}})

    async def open_ticket(self, usuario: str, resumen: str, trace_id: str | None = None,
                          equipo: str = "gobierno_datos") -> str:
        tid = self._new_ticket_id()
        self.tickets.append({"id": tid, "usuario": usuario, "equipo": equipo, "resumen": resumen, "trace_id": trace_id,
                             "estado": "abierto", "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        await self.audit("ticket", usuario, trace_id, sha256(resumen), None, {"ticket": tid})
        return tid

    async def list_tickets(self, estado: str | None = "abierto", limit: int = 50) -> list[dict]:
        rows = [t for t in self.tickets if estado is None or t.get("estado", "abierto") == estado]
        return list(reversed(rows))[:limit]

    async def close_ticket(self, ticket_id: str, usuario: str, nota: str | None = None) -> bool:
        for t in self.tickets:
            if t["id"] == ticket_id and t.get("estado", "abierto") == "abierto":
                t["estado"] = "cerrado"
                await self.audit("ticket_cerrado", usuario, t.get("trace_id"), sha256(nota or ""), None, {"ticket": ticket_id})
                return True
        return False

    def _new_ticket_id(self) -> str:
        return f"TKT-{next(self._tk):05d}"

    async def add_historial(self, session_id: str, usuario: str, rol: str, contenido: str) -> None:
        self.historial.append({"session_id": session_id, "usuario": usuario, "rol": rol, "contenido": contenido})

    async def add_feedback(self, trace_id: str, usuario: str, ok: bool, comentario: str | None) -> None:
        self.feedback.append({"trace_id": trace_id, "usuario": usuario, "ok": ok, "comentario": comentario})

    async def close(self) -> None:
        pass


class PgStorage(MemoryStorage):
    """Escribe/lee en Neon. Los errores de auditoría no tumban el turno (se registran en log)."""

    def __init__(self, url: str):
        super().__init__()
        self.url = url

    async def _exec(self, sql: str, params: tuple = (), fetch: bool = False):
        import psycopg
        from psycopg.rows import dict_row

        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True, row_factory=dict_row) as c:
            cur = await c.execute(sql, params)
            if fetch:
                return await cur.fetchall()
        return None

    async def audit(self, evento, usuario, trace_id=None, sha=None, layer=None, detalle=None) -> None:
        await super().audit(evento, usuario, trace_id, sha, layer, detalle)
        try:
            await self._exec(
                "INSERT INTO auditoria (trace_id, usuario, evento, sha256, guardrail_layer, detalle) "
                "VALUES (%s,%s,%s,%s,%s,%s::jsonb)",
                (trace_id, usuario, evento, sha, layer, json.dumps(detalle or {})))
        except Exception as e:  # pragma: no cover
            log.error("auditoria no persistida: %s", type(e).__name__)

    async def add_historial(self, session_id, usuario, rol, contenido) -> None:
        try:
            await self._exec("INSERT INTO historial (session_id, usuario, rol, contenido) VALUES (%s,%s,%s,%s)",
                             (session_id, usuario, rol, contenido))
        except Exception as e:  # pragma: no cover
            log.error("historial no persistido: %s", type(e).__name__)

    def _new_ticket_id(self) -> str:
        return "TKT-" + uuid.uuid4().hex[:8].upper()      # unico entre reinicios y replicas

    async def open_ticket(self, usuario, resumen, trace_id=None, equipo="gobierno_datos") -> str:
        tid = await super().open_ticket(usuario, resumen, trace_id, equipo)    # memoria + auditoría
        try:
            await self._exec("INSERT INTO tickets (id, usuario, equipo, resumen, estado, trace_id) "
                             "VALUES (%s,%s,%s,%s,%s,%s)", (tid, usuario, equipo, resumen, "abierto", trace_id))
        except Exception as e:  # pragma: no cover
            log.error("ticket no persistido: %s", type(e).__name__)
        return tid

    async def list_tickets(self, estado="abierto", limit=50) -> list[dict]:
        sql = "SELECT id, ts, usuario, equipo, resumen, estado, trace_id FROM tickets"
        params: tuple = ()
        if estado is not None:
            sql += " WHERE estado = %s"
            params = (estado,)
        rows = await self._exec(sql + " ORDER BY ts DESC LIMIT %s", params + (int(limit),), fetch=True) or []
        return [{**r, "ts": r["ts"].isoformat() if r.get("ts") else None} for r in rows]

    async def close_ticket(self, ticket_id, usuario, nota=None) -> bool:
        rows = await self._exec("UPDATE tickets SET estado = 'cerrado' WHERE id = %s AND estado = 'abierto' "
                                "RETURNING trace_id", (ticket_id,), fetch=True)
        if not rows:
            return False
        await self.audit("ticket_cerrado", usuario, rows[0].get("trace_id"), sha256(nota or ""), None, {"ticket": ticket_id})
        return True

    async def add_feedback(self, trace_id, usuario, ok, comentario) -> None:
        await self._exec("INSERT INTO feedback (trace_id, usuario, ok, comentario) VALUES (%s,%s,%s,%s)",
                         (trace_id, usuario, ok, comentario))


def make_storage(settings) -> MemoryStorage:
    if settings.database_url:
        return PgStorage(settings.database_url)
    return MemoryStorage()
