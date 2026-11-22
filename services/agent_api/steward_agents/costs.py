"""Costo en USD por llamada (precios por 1M de tokens)."""
from __future__ import annotations

# cache_read de Haiku no fue provisto: se asume 10 % del precio de entrada.
# cache_write (creación de caché) se asume 125 % del precio de entrada.
PRICES = {
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    "claude-sonnet-5-5": {"in": 2.00, "out": 10.00, "cache_read": 0.10, "cache_write": 2.50},
}


def cost_usd(model: str, input_tokens: int = 0, output_tokens: int = 0,
             cache_read: int = 0, cache_write: int = 0) -> float:
    """input_tokens excluye los tokens de caché (así los reporta la API)."""
    p = PRICES.get(model) or PRICES["claude-sonnet-5-5"]  # modelo desconocido: precio conservador
    total = (input_tokens * p["in"] + output_tokens * p["out"]
             + cache_read * p["cache_read"] + cache_write * p["cache_write"])
    return round(total / 1_000_000, 8)
