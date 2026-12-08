"""Proveedor para APIs compatibles con OpenAI: Ollama (local) y Gemini (Google AI Studio).

Los dos hablan el mismo protocolo, así que un solo cliente cubre ambos; cambian la URL base, la
clave y el tiempo máximo. Cualquier fallo se señala con ProviderError para que la cadena de
conmutación pase al siguiente proveedor.
"""

import json
import uuid

import httpx2

from app.billing import input_token_bound
from app.providers.base import ChatRequest, ChatResult, ProviderError


class OpenAICompatibleProvider:
    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        client: httpx2.AsyncClient,
        timeout: float,
        message_overhead: int,
        tools_overhead: int,
        api_key: str | None = None,
        requires_key: bool = False,
        signs_tool_calls: bool = False,
    ):
        self.name = name
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.client = client
        self.timeout = timeout
        self.message_overhead = message_overhead
        self.tools_overhead = tools_overhead
        self.api_key = api_key
        self.requires_key = requires_key
        self.signs_tool_calls = signs_tool_calls  # Gemini 3+: exige la firma en el turno siguiente

    async def complete(self, request: ChatRequest) -> ChatResult:
        if self.requires_key and not self.api_key:
            raise ProviderError(self.name, "sin clave configurada")
        body: dict = {
            "model": request.model,
            "messages": _with_signatures(request.messages)
            if self.signs_tool_calls
            else request.messages,
            # Siempre: así el costo real nunca supera lo reservado (regla de costo del contrato).
            "max_tokens": request.max_tokens,
        }
        for field in (
            "temperature",
            "top_p",
            "stop",
            "response_format",
            "tools",
            "tool_choice",
            "parallel_tool_calls",
        ):
            if (value := getattr(request, field)) is not None:
                body[field] = value
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

        try:
            response = await self.client.post(
                self.url, json=body, headers=headers, timeout=self.timeout
            )
        except httpx2.TimeoutException as exc:
            raise ProviderError(self.name, f"sin respuesta en {self.timeout:g} s") from exc
        except httpx2.HTTPError as exc:
            # Solo el tipo de error: el mensaje podría incluir la URL o detalles de la red.
            raise ProviderError(self.name, f"error de red ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise ProviderError(self.name, f"HTTP {response.status_code}{_error_code(response)}")

        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
            content = message.get("content")
            tool_calls = _tool_calls(message.get("tool_calls"))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError(self.name, "respuesta con formato inesperado") from exc
        if not tool_calls and not isinstance(content, str):
            raise ProviderError(self.name, "respuesta sin texto")
        if tool_calls:
            finish_reason = "tool_calls"
        else:
            finish_reason = "length" if choice.get("finish_reason") == "length" else "stop"

        prompt_tokens, completion_tokens = self._billable_tokens(data.get("usage"), request)
        return ChatResult(
            content=content if isinstance(content, str) else "",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            finish_reason=finish_reason,
            model=request.model,  # el nombre de model_prices, con el que se cobra
            tool_calls=tool_calls,
        )

    def _billable_tokens(self, usage: dict | None, request: ChatRequest) -> tuple[int, int]:
        """Tokens que se cobran (docs/contrato-api.md, «Regla de costo»)."""
        try:
            prompt = int(usage["prompt_tokens"])
            completion = int(usage["completion_tokens"])
            total = int(usage.get("total_tokens") or 0)
        except (TypeError, KeyError, ValueError):
            # Sin usage no se puede medir: se cobra la cota superior, igual a lo reservado con el
            # precio de este modelo, así nunca se cobra de menos ni por encima de la reserva.
            bound = input_token_bound(
                request.messages, self.message_overhead, request.tools, self.tools_overhead
            )
            return bound, request.max_tokens
        # Algunos proveedores (Gemini) no cuentan el razonamiento en completion_tokens pero sí en
        # total_tokens: se cobra lo que facturan.
        return prompt, max(completion, total - prompt)


def _tool_calls(raw) -> list[dict] | None:
    """Las llamadas del modelo en la forma de OpenAI (#62). Gemini puede omitir el id, y algún
    proveedor manda los argumentos como objeto: se normalizan a texto JSON."""
    if not raw:
        return None
    calls = []
    for call in raw:
        function = call["function"]
        arguments = function.get("arguments") or "{}"
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments, ensure_ascii=False)
        normalized = {
            "id": call.get("id") or f"call_{uuid.uuid4().hex[:24]}",
            "type": "function",
            "function": {"name": function["name"], "arguments": arguments},
        }
        if call.get("extra_content"):  # la firma de Gemini: el cliente la devuelve tal cual
            normalized["extra_content"] = call["extra_content"]
        calls.append(normalized)
    return calls


# Valor que Google documenta para llamadas sin firma (p. ej. de otro modelo, o de un cliente que
# no la conserva, como LangChain): https://ai.google.dev/gemini-api/docs/thought-signatures
SKIP_SIGNATURE = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def _with_signatures(messages: list[dict]) -> list[dict]:
    """Copia de los mensajes en la que toda llamada sin firma lleva el valor de reemplazo."""
    result = []
    for m in messages:
        if m.get("tool_calls"):
            m = m | {
                "tool_calls": [
                    c if c.get("extra_content") else c | {"extra_content": SKIP_SIGNATURE}
                    for c in m["tool_calls"]
                ]
            }
        result.append(m)
    return result


def _error_code(response: httpx2.Response) -> str:
    """El código de error del proveedor, si viene en formato OpenAI; nunca el cuerpo entero."""
    try:
        error = response.json()
        if isinstance(error, list):  # Gemini a veces envuelve el error en una lista
            error = error[0]
        error = error.get("error", {})
        # Texto antes que número: Gemini manda code=400 y status="INVALID_ARGUMENT".
        candidates = (error.get("status"), error.get("code"), error.get("type"))
        code = next((v for v in candidates if isinstance(v, str)), None)
    except (ValueError, AttributeError, IndexError, TypeError):
        return ""
    return f" ({str(code)[:40]})" if code else ""
