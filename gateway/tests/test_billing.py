import asyncio
from decimal import Decimal

import pytest

from app.billing import Price, actual_cost, estimate_cost
from app.providers import ChatRequest, MockProvider

MOCK_1 = Price(Decimal("1.000000"), Decimal("10.000000"))  # db/seed.sql
GEMINI = Price(Decimal("0.300000"), Decimal("2.500000"))
OVERHEAD = 16


def test_estimacion_exacta_con_los_precios_del_seed():
    messages = [{"role": "user", "content": "Hola"}]  # 4 + 4 + 16 = 24 tokens de entrada
    assert estimate_cost(messages, 512, MOCK_1, OVERHEAD) == Decimal("0.005144")


def test_costo_real_exacto():
    assert actual_cost(5, 50, MOCK_1) == Decimal("0.000505")
    assert actual_cost(1, 1, GEMINI) == Decimal("0.0000028")


def test_doce_decimales_sin_redondeo():
    # 1 token a 0.000001 USD/M: el caso más fino que admiten los tipos del contrato.
    costo = actual_cost(1, 0, Price(Decimal("0.000001"), Decimal("0")))
    assert costo == Decimal("0.000000000001")
    assert costo.as_tuple().exponent >= -12


@pytest.mark.parametrize(
    "content", ["Hola", "x" * 4000, "ñandú 🚀 " * 300, ""], ids=["corto", "largo", "utf8", "vacio"]
)
@pytest.mark.parametrize("price", [MOCK_1, GEMINI], ids=["mock-1", "gemini"])
def test_la_estimacion_es_cota_superior_con_max_tokens_completo(content, price):
    """El mock gasta todo max_tokens (finish_reason=length): lo cobrado no supera lo reservado."""
    messages = [
        {"role": "system", "content": "Eres conciso."},
        {"role": "user", "content": content},
    ]
    max_tokens = 7
    result = asyncio.run(MockProvider(0, 0.0).complete(ChatRequest("mock-1", messages, max_tokens)))
    assert result.completion_tokens == max_tokens
    reservado = estimate_cost(messages, max_tokens, price, OVERHEAD)
    cobrado = actual_cost(result.prompt_tokens, result.completion_tokens, price)
    assert cobrado <= reservado
