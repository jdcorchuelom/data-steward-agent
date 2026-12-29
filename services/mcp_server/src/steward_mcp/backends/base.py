"""Lakehouse backend interface. Two implementations: FakeLakehouse and AwsLakehouse."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from typing import Any

SAMPLE_ROWS = 5


def nombre_filtro(id_solicitud: str, tabla: str, usuario: str) -> str:
    """Deterministic data cell filter name: stw_<id>_<usuario>_<db>_<tabla>.

    The user is part of the name because Lake Formation only lets data lake admins list
    other principals' permissions: the executor finds a user's grants by listing filters."""
    sid = re.sub(r"[^A-Za-z0-9]", "", str(id_solicitud))[:8]
    u = re.sub(r"[^A-Za-z0-9]", "", str(usuario))
    t = re.sub(r"[^A-Za-z0-9_]", "_", tabla.replace(".", "_"))
    return f"stw_{sid}_{u}_{t}"[:250]


def es_filtro_de(nombre: str, usuario: str) -> bool:
    u = re.sub(r"[^A-Za-z0-9]", "", str(usuario))
    return re.match(rf"^stw_[A-Za-z0-9]{{1,8}}_{re.escape(u)}_", nombre or "") is not None


def expresion_filtro(filtro_pais: str | None) -> str | None:
    return f"pais_iso = '{filtro_pais}'" if filtro_pais else None


class Lakehouse(ABC):
    # El servicio lo conecta para medir el consumo: recibe {tabla, operacion, usuario, estado, bytes, ms} por consulta.
    on_query: Callable[[dict[str, Any]], None] | None = None

    @abstractmethod
    def obtener_tabla(self, tabla: str) -> dict[str, Any]:
        """{"tabla","capa","dominio","pais","owner","columnas":[{name,type,descripcion,pii,fin_sensible}]}"""

    @abstractmethod
    def muestrear_columna(self, tabla: str, columna: str, n: int) -> list[str | None]:
        """Raw values (n max). They never leave the service: the caller masks them."""

    @abstractmethod
    def perfilar(self, tabla: str, n: int, usuario: str | None = None) -> dict[str, Any]:
        """{"filas","archivos","datos_en","columnas","muestra"}. Raw rows: the caller masks them."""

    @abstractmethod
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
        """Create the data cell filter and grant SELECT to the user's role. Returns the filter name."""

    @abstractmethod
    def revocar(self, *, id_solicitud: str, usuario: str, tabla: str) -> None:
        """Revoke the grant and delete the filter (idempotent)."""

    @abstractmethod
    def listar_permisos(self, usuario: str) -> list[dict[str, Any]]:
        """[{"tabla","filtro_nombre","filtro","columnas_excluidas"}]"""

    @abstractmethod
    def verificar_acceso(self, usuario: str, tabla: str) -> dict[str, Any]:
        """Contract: {"permitido","error","columnas_visibles","filas_muestra","paises_visibles"} (+ "muestra")."""

    @abstractmethod
    def aplicar_tags(self, tabla: str, columna: str, pii: str, fin_sensible: str) -> None:
        """Set the pii and fin_sensible LF-Tags on a column."""

    def ping(self) -> bool:
        return True
