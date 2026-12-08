"""Proveedor simulado para pruebas de carga: sin costo y con tokens deterministas."""

import asyncio
import json
import math
import random

from app.providers.base import ChatRequest, ChatResult, ProviderError
from app.providers.json_ejemplo import ejemplo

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
        if request.response_format is not None:
            return self._json(request)
        completion_tokens = min(request.max_tokens, COMPLETION_TOKENS)
        return ChatResult(
            # Una palabra por token: el contenido refleja exactamente el uso reportado.
            content=" ".join(["simulada"] * completion_tokens),
            prompt_tokens=count_prompt_tokens(request.messages),
            completion_tokens=completion_tokens,
            finish_reason="length" if completion_tokens < COMPLETION_TOKENS else "stop",
            model=request.model,
        )

    def _json(self, request: ChatRequest) -> ChatResult:
        """Salida en JSON (#60): un objeto mínimo que cumple el esquema, o uno fijo con
        json_object. Los tokens se cuentan como la entrada (~4 bytes por token), sin pasar del
        límite de salida: el costo sigue sin superar lo reservado."""
        formato = request.response_format
        if formato["type"] == "json_schema":
            valor = ejemplo(formato["json_schema"]["schema"])
        else:
            valor = {"respuesta": "simulada"}
        content = json.dumps(valor, ensure_ascii=False)
        completion_tokens = min(request.max_tokens, math.ceil(len(content.encode("utf-8")) / 4))
        return ChatResult(
            content=content,
            prompt_tokens=count_prompt_tokens(request.messages),
            completion_tokens=completion_tokens,
            finish_reason="stop",
            model=request.model,
        )
