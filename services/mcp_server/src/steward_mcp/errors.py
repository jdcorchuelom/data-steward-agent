"""Error type mapped to the contract error shape {"error": {"code", "mensaje"}}."""
from __future__ import annotations


class StewardError(Exception):
    def __init__(self, code: str, mensaje: str):
        super().__init__(mensaje)
        self.code = code
        self.mensaje = mensaje

    def to_dict(self) -> dict:
        return {"error": {"code": self.code, "mensaje": self.mensaje}}
