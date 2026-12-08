"""Proveedor simulado para pruebas de carga: sin costo y con tokens deterministas."""

import asyncio
import json
import math
import random
import uuid

from app.providers.base import ChatRequest, ChatResult, ProviderError
from app.providers.json_ejemplo import ejemplo

# Tokens de respuesta si el límite de salida lo permite.
COMPLETION_TOKENS = 50
# Tokens de plantilla por mensaje; queda por debajo de MESSAGE_OVERHEAD_TOKENS del contrato.
MESSAGE_TOKENS = 4


def _tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / 4)


def count_prompt_tokens(request: ChatRequest) -> int:
    """Aproxima un tokenizer real (~4 bytes por token). Siempre ≤ la estimación del contrato
    (bytes UTF-8 + MESSAGE_OVERHEAD_TOKENS por mensaje, y las herramientas por bytes), así el
    costo real nunca supera lo reservado."""
    total = 0
    for m in request.messages:
        total += _tokens(m.get("content") or "") + MESSAGE_TOKENS
        if m.get("tool_calls"):
            total += _tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
    if request.tools:
        total += _tokens(json.dumps(request.tools, ensure_ascii=False))
    return total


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
        if (
            request.tools
            and request.tool_choice != "none"
            and request.messages[-1]["role"] != "tool"
        ):
            return self._tool_call(request)
        if request.response_format is not None:
            return self._json(request)
        completion_tokens = min(request.max_tokens, COMPLETION_TOKENS)
        return ChatResult(
            # Una palabra por token: el contenido refleja exactamente el uso reportado.
            content=" ".join(["simulada"] * completion_tokens),
            prompt_tokens=count_prompt_tokens(request),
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
            prompt_tokens=count_prompt_tokens(request),
            completion_tokens=completion_tokens,
            finish_reason="stop",
            model=request.model,
        )

    def _tool_call(self, request: ChatRequest) -> ChatResult:
        """Herramientas (#62): llama a la función de tool_choice, o a la primera, con argumentos
        de ejemplo que cumplen su esquema. Cuando recibe el resultado (un mensaje «tool»),
        responde texto: así un agente completo se prueba sin un modelo real."""
        elegida = (
            request.tool_choice["function"]["name"]
            if isinstance(request.tool_choice, dict)
            else None
        )
        function = next(
            t["function"] for t in request.tools if elegida in (None, t["function"]["name"])
        )
        arguments = json.dumps(
            ejemplo(function.get("parameters") or {"type": "object"}), ensure_ascii=False
        )
        call = {
            "id": f"call_{uuid.uuid4().hex[:24]}",
            "type": "function",
            "function": {"name": function["name"], "arguments": arguments},
        }
        return ChatResult(
            content="",
            prompt_tokens=count_prompt_tokens(request),
            completion_tokens=min(request.max_tokens, _tokens(function["name"] + arguments)),
            finish_reason="tool_calls",
            model=request.model,
            tool_calls=[call],
        )
