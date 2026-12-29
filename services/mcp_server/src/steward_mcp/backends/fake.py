"""In-memory backend: catalog from JSON, grants and data cell filters in memory."""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from .. import synthetic
from ..catalog import Catalog
from ..errors import StewardError
from .base import SAMPLE_ROWS, Lakehouse, expresion_filtro, nombre_filtro


class FakeLakehouse(Lakehouse):
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self._lock = threading.Lock()
        # (usuario, tabla, filtro_nombre) -> grant dict
        self.grants: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.tag_overrides: dict[tuple[str, str], dict[str, str]] = {}

    # ---------------------------------------------------------------- reads
    def _columnas(self, tabla: str) -> list[dict[str, Any]]:
        t = self.catalog.get(tabla)
        cols = []
        for c in t.columns:
            cc = dict(c)
            cc.update(self.tag_overrides.get((tabla, c["name"]), {}))
            cols.append(cc)
        return cols

    def obtener_tabla(self, tabla: str) -> dict[str, Any]:
        t = self.catalog.get(tabla)
        return {
            "tabla": t.fqn,
            "capa": t.capa,
            "dominio": t.dominio,
            "pais": t.pais,
            "owner": t.owner,
            "columnas": [
                {k: c.get(k) for k in ("name", "type", "descripcion", "pii", "fin_sensible")}
                for c in self._columnas(tabla)
            ],
        }

    def muestrear_columna(self, tabla: str, columna: str, n: int) -> list[str | None]:
        t = self.catalog.get(tabla)
        col = t.column(columna)
        if col is None:
            raise StewardError("columna_no_existe", f"La columna '{columna}' no existe en {tabla}.")
        if col.get("muestras"):  # optional fixture/generator-provided samples
            return list(col["muestras"])[:n]
        return synthetic.valores(t, columna, n)

    def perfilar(self, tabla: str, n: int, usuario: str | None = None) -> dict[str, Any]:
        t = self.catalog.get(tabla)
        if self.on_query:
            self.on_query({"tabla": tabla, "operacion": "perfil", "usuario": usuario, "estado": "SUCCEEDED",
                           "bytes": 1000, "ms": 5})
        cols = [c["name"] for c in t.columns]
        vals = [self.muestrear_columna(tabla, c, n) for c in cols]
        return {"filas": 1000, "archivos": 1, "datos_en": None, "columnas": cols,
                "muestra": [list(r) for r in zip(*vals, strict=False)]}

    # --------------------------------------------------------------- writes
    def otorgar(
        self,
        *,
        id_solicitud: str,
        usuario: str,
        tabla: str,
        filtro_pais: str | None,
        columnas_excluidas: list[str],
        expira_en: datetime,
    ) -> str:
        self.catalog.get(tabla)
        name = nombre_filtro(id_solicitud, tabla, usuario)
        with self._lock:
            self.grants[(usuario, tabla, name)] = {
                "tabla": tabla,
                "filtro_nombre": name,
                "filtro": expresion_filtro(filtro_pais),
                "filtro_pais": filtro_pais,
                "columnas_excluidas": list(columnas_excluidas),
                "expira_en": expira_en,
                "id_solicitud": id_solicitud,
            }
        return name

    def revocar(self, *, id_solicitud: str, usuario: str, tabla: str) -> None:
        with self._lock:
            self.grants.pop((usuario, tabla, nombre_filtro(id_solicitud, tabla, usuario)), None)

    def aplicar_tags(self, tabla: str, columna: str, pii: str, fin_sensible: str) -> None:
        t = self.catalog.get(tabla)
        if t.column(columna) is None:
            raise StewardError("columna_no_existe", f"La columna '{columna}' no existe en {tabla}.")
        self.tag_overrides[(tabla, columna)] = {"pii": pii, "fin_sensible": fin_sensible}

    # --------------------------------------------------------------- access
    def listar_permisos(self, usuario: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "tabla": g["tabla"],
                    "filtro_nombre": g["filtro_nombre"],
                    "filtro": g["filtro"],
                    "columnas_excluidas": g["columnas_excluidas"],
                }
                for (u, _t, _f), g in self.grants.items()
                if u == usuario
            ]

    def verificar_acceso(self, usuario: str, tabla: str) -> dict[str, Any]:
        t = self.catalog.get(tabla)
        with self._lock:
            gs = [g for (u, tb, _f), g in self.grants.items() if u == usuario and tb == tabla]
        if not gs:
            return {
                "permitido": False,
                "error": f"AccessDenied: persona-{usuario} no tiene permisos Lake Formation sobre {tabla}",
                "columnas_visibles": [],
                "filas_muestra": 0,
                "paises_visibles": [],
            }
        # Lake Formation semantics: grants are additive (union of columns and rows).
        todas = [c["name"] for c in self._columnas(tabla)]
        visibles: list[str] = []
        for c in todas:
            if any(c not in g["columnas_excluidas"] for g in gs):
                visibles.append(c)
        if any(g["filtro_pais"] is None for g in gs):
            paises = t.paises()
        else:
            paises = sorted({g["filtro_pais"] for g in gs})
        info = {c["name"]: c for c in self._columnas(tabla)}
        muestra = []
        for i in range(SAMPLE_ROWS):
            row: dict[str, Any] = {}
            for c in visibles:
                meta = info[c]
                if c == "pais_iso":
                    row[c] = paises[i % len(paises)]
                elif meta.get("pii", "no") != "no" or meta.get("fin_sensible", "no") != "no":
                    row[c] = "***"
                elif any(k in (meta.get("type") or "").lower() for k in ("int", "double", "decimal", "float")):
                    row[c] = i + 1
                else:
                    row[c] = f"{c}_{i + 1}"
            muestra.append(row)
        return {
            "permitido": True,
            "error": None,
            "columnas_visibles": visibles,
            "filas_muestra": len(muestra),
            "paises_visibles": paises,
            "muestra": muestra,
        }
