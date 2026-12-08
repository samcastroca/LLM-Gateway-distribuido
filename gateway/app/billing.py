"""Regla de costo del contrato de API (docs/contrato-api.md), con dinero exacto.

Precios en USD por millón de tokens con 6 decimales; tokens enteros; el resultado tiene a lo sumo
12 decimales, la escala de spent: nada se redondea y spent cuadra exacto con los costos.
"""

import json
from dataclasses import dataclass
from decimal import Decimal

MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    input_usd_per_mtok: Decimal
    output_usd_per_mtok: Decimal


def _bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _json_bytes(value) -> int:
    return _bytes(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def input_token_bound(
    messages: list[dict],
    overhead: int,
    tools: list[dict] | None = None,
    tools_overhead: int = 0,
) -> int:
    """Cota superior de los tokens de entrada: cada token cubre al menos un byte.

    Con herramientas (#62) también cuentan su definición y las llamadas de los mensajes, que el
    proveedor pone en el prompt, más tools_overhead por la plantilla que las presenta."""
    total = 0
    for m in messages:
        total += _bytes(m["role"]) + _bytes(m.get("content") or "") + overhead
        if m.get("tool_calls"):
            total += _json_bytes(m["tool_calls"])
        if m.get("tool_call_id"):
            total += _bytes(m["tool_call_id"])
    if tools:
        total += _json_bytes(tools) + tools_overhead
    return total


def estimate_cost(
    messages: list[dict],
    max_tokens: int,
    price: Price,
    overhead: int,
    tools: list[dict] | None = None,
    tools_overhead: int = 0,
) -> Decimal:
    """Cota superior: la entrada por bytes, y la salida nunca pasa de max_tokens porque el
    gateway siempre envía ese límite al proveedor."""
    return (
        input_token_bound(messages, overhead, tools, tools_overhead) * price.input_usd_per_mtok
        + max_tokens * price.output_usd_per_mtok
    ) / MILLION


def max_price(prices: list[Price]) -> Price:
    """Precio para estimar una cadena: no se sabe de antemano qué eslabón responderá."""
    return Price(
        max(p.input_usd_per_mtok for p in prices), max(p.output_usd_per_mtok for p in prices)
    )


def actual_cost(prompt_tokens: int, completion_tokens: int, price: Price) -> Decimal:
    return (
        prompt_tokens * price.input_usd_per_mtok + completion_tokens * price.output_usd_per_mtok
    ) / MILLION
