import asyncio
import random
import time

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.providers import ChatRequest, MockProvider, ProviderError
from app.providers.mock import COMPLETION_TOKENS

MESSAGE_OVERHEAD_TOKENS = 16  # valor por defecto del contrato de API


def request(content: str = "¿Qué es Raft?", max_tokens: int = 200) -> ChatRequest:
    return ChatRequest(
        model="mock-1",
        messages=[
            {"role": "system", "content": "Eres conciso."},
            {"role": "user", "content": content},
        ],
        max_tokens=max_tokens,
    )


def complete(provider: MockProvider, req: ChatRequest):
    return asyncio.run(provider.complete(req))


def contract_estimate(req: ChatRequest) -> int:
    return sum(
        len(m["role"].encode()) + len(m["content"].encode()) + MESSAGE_OVERHEAD_TOKENS
        for m in req.messages
    )


def test_misma_entrada_mismos_tokens():
    a = complete(MockProvider(0, 0.0), request())
    b = complete(MockProvider(0, 0.0), request())
    assert a == b


def test_tokens_crecen_con_el_texto_y_no_superan_la_estimacion():
    corto = complete(MockProvider(0, 0.0), request("hola"))
    largo = complete(MockProvider(0, 0.0), request("hola " * 200 + "ñandú 🚀"))
    assert largo.prompt_tokens > corto.prompt_tokens
    for req, res in [(request("hola"), corto), (request("hola " * 200 + "ñandú 🚀"), largo)]:
        assert res.prompt_tokens <= contract_estimate(req)


def test_respeta_el_limite_de_salida():
    libre = complete(MockProvider(0, 0.0), request(max_tokens=200))
    assert (libre.completion_tokens, libre.finish_reason) == (COMPLETION_TOKENS, "stop")
    recortada = complete(MockProvider(0, 0.0), request(max_tokens=7))
    assert (recortada.completion_tokens, recortada.finish_reason) == (7, "length")
    assert len(recortada.content.split()) == 7


def test_error_rate_1_siempre_falla():
    provider = MockProvider(0, 1.0, rng=random.Random(0))
    for _ in range(20):
        with pytest.raises(ProviderError) as info:
            complete(provider, request())
        assert info.value.provider == "mock"


def test_error_rate_0_nunca_falla():
    provider = MockProvider(0, 0.0, rng=random.Random(0))
    for _ in range(20):
        complete(provider, request())


def test_respeta_la_latencia():
    inicio = time.monotonic()
    complete(MockProvider(200, 0.0), request())
    assert 0.2 <= time.monotonic() - inicio < 0.4


def test_no_bloquea_el_event_loop():
    provider = MockProvider(200, 0.0)

    async def diez_a_la_vez():
        await asyncio.gather(*(provider.complete(request()) for _ in range(10)))

    inicio = time.monotonic()
    asyncio.run(diez_a_la_vez())
    assert time.monotonic() - inicio < 0.5  # en serie serían 2 s


def test_settings_valida_el_rango_de_error(monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "x")
    monkeypatch.setenv("MOCK_ERROR_RATE", "1.5")
    with pytest.raises(ValidationError):
        Settings()
