"""Proveedor simulado para pruebas de carga: sin costo y con tokens deterministas."""

import asyncio
import math
import random

from app.providers.base import ChatRequest, ChatResult, ProviderError

# Tokens de respuesta si el límite de salida lo permite.
COMPLETION_TOKENS = 50
# Tokens de plantilla por mensaje; queda por debajo de MESSAGE_OVERHEAD_TOKENS del contrato.
MESSAGE_TOKENS = 4


def count_prompt_tokens(messages: list[dict[str, str]]) -> int:
    """Aproxima un tokenizer real (~4 bytes por token). Siempre ≤ la estimación del contrato
    (bytes UTF-8 + MESSAGE_OVERHEAD_TOKENS por mensaje), así el costo real nunca supera lo
    reservado."""
    return sum(math.ceil(len(m["content"].encode("utf-8")) / 4) + MESSAGE_TOKENS for m in messages)


class MockProvider:
    name = "mock"

    def __init__(self, latency_ms: int, error_rate: float, rng: random.Random | None = None):
        self.latency_ms = latency_ms
        self.error_rate = error_rate
        self.rng = rng or random.Random()

    async def complete(self, request: ChatRequest) -> ChatResult:
        await asyncio.sleep(self.latency_ms / 1000)
        if self.rng.random() < self.error_rate:
            raise ProviderError(self.name, "fallo simulado")
        completion_tokens = min(request.max_tokens, COMPLETION_TOKENS)
        return ChatResult(
            # Una palabra por token: el contenido refleja exactamente el uso reportado.
            content=" ".join(["simulada"] * completion_tokens),
            prompt_tokens=count_prompt_tokens(request.messages),
            completion_tokens=completion_tokens,
            finish_reason="length" if completion_tokens < COMPLETION_TOKENS else "stop",
            model=request.model,
        )
