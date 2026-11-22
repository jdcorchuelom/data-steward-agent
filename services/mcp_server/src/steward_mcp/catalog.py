"""Catalog (CONTRACTS section 3) loaded from catalog.json."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import PAISES
from .errors import StewardError


@dataclass
class Table:
    database: str
    name: str
    descripcion: str
    pais: str
    owner: str
    capa: str
    dominio: str
    columns: list[dict[str, Any]]
    s3_prefix: str | None = None

    @property
    def fqn(self) -> str:
        return f"{self.database}.{self.name}"

    def column(self, name: str) -> dict[str, Any] | None:
        for c in self.columns:
            if c["name"] == name:
                return c
        return None

    def paises(self) -> list[str]:
        return list(PAISES) if self.pais == "multi" else [self.pais]


class Catalog:
    def __init__(self, data: dict[str, Any]):
        self.databases = {d["name"]: d for d in data.get("databases", [])}
        self._tables: dict[str, Table] = {}
        for t in data.get("tables", []):
            db = self.databases.get(t["database"], {})
            cols = []
            for c in t.get("columns", []):
                cc = dict(c)
                cc.setdefault("pii", "no")
                cc.setdefault("fin_sensible", "no")
                cc.setdefault("descripcion", "")
                cols.append(cc)
            tab = Table(
                database=t["database"],
                name=t["name"],
                descripcion=t.get("descripcion", ""),
                # normalised: 'multi' lowercase, ISO codes uppercase (the generated catalog uses lowercase)
                pais=("multi" if str(t.get("pais", "multi")).lower() == "multi" else str(t["pais"]).upper()),
                owner=t.get("owner", ""),
                capa=t.get("capa") or db.get("capa", ""),
                dominio=t.get("dominio") or db.get("dominio", ""),
                columns=cols,
                s3_prefix=t.get("s3_prefix"),
            )
            self._tables[tab.fqn] = tab

    @classmethod
    def load(cls, path: Path | str) -> "Catalog":
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(
                f"Catalog not found at {p}. Set CATALOG_PATH or generate data/catalog/catalog.json."
            )
        with open(p, "r", encoding="utf-8") as f:
            return cls(json.load(f))

    def tables(self) -> list[Table]:
        return list(self._tables.values())

    def has(self, fqn: str) -> bool:
        return fqn in self._tables

    def get(self, fqn: str) -> Table:
        t = self._tables.get(fqn)
        if t is None:
            raise StewardError("tabla_no_existe", f"La tabla '{fqn}' no existe en el catalogo.")
        return t

    def owners(self) -> set[str]:
        return {t.owner for t in self._tables.values()}
