"""Regla de costo del contrato de API (docs/contrato-api.md), con dinero exacto.

Precios en USD por millón de tokens con 6 decimales; tokens enteros; el resultado tiene a lo sumo
12 decimales, la escala de spent: nada se redondea y spent cuadra exacto con los costos.
"""

from dataclasses import dataclass
from decimal import Decimal

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    input_usd_per_mtok: Decimal
    output_usd_per_mtok: Decimal


def estimate_cost(
    messages: list[dict[str, str]], max_tokens: int, price: Price, overhead: int
) -> Decimal:
    """Cota superior: cada token cubre al menos un byte, y la salida nunca pasa de max_tokens
    porque el gateway siempre envía ese límite al proveedor."""
    input_tokens = sum(
        len(m["role"].encode("utf-8")) + len(m["content"].encode("utf-8")) + overhead
        for m in messages
    )
    return (
        input_tokens * price.input_usd_per_mtok + max_tokens * price.output_usd_per_mtok
    ) / MILLION


def actual_cost(prompt_tokens: int, completion_tokens: int, price: Price) -> Decimal:
    return (
        prompt_tokens * price.input_usd_per_mtok + completion_tokens * price.output_usd_per_mtok
    ) / MILLION
