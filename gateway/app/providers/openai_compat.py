"""Proveedor para APIs compatibles con OpenAI: Ollama (local) y Gemini (Google AI Studio).

Los dos hablan el mismo protocolo, así que un solo cliente cubre ambos; cambian la URL base, la
clave y el tiempo máximo. Cualquier fallo se señala con ProviderError para que la cadena de
conmutación pase al siguiente proveedor.
"""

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
        api_key: str | None = None,
        requires_key: bool = False,
    ):
        self.name = name
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.client = client
        self.timeout = timeout
        self.message_overhead = message_overhead
        self.api_key = api_key
        self.requires_key = requires_key

    async def complete(self, request: ChatRequest) -> ChatResult:
        if self.requires_key and not self.api_key:
            raise ProviderError(self.name, "sin clave configurada")
        body: dict = {
            "model": request.model,
            "messages": request.messages,
            # Siempre: así el costo real nunca supera lo reservado (regla de costo del contrato).
            "max_tokens": request.max_tokens,
        }
        for field in ("temperature", "top_p", "stop", "response_format"):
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
            content = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError(self.name, "respuesta con formato inesperado") from exc
        if not isinstance(content, str):
            raise ProviderError(self.name, "respuesta sin texto")

        prompt_tokens, completion_tokens = self._billable_tokens(data.get("usage"), request)
        return ChatResult(
            content=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            finish_reason="length" if choice.get("finish_reason") == "length" else "stop",
            model=request.model,  # el nombre de model_prices, con el que se cobra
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
            return input_token_bound(request.messages, self.message_overhead), request.max_tokens
        # Algunos proveedores (Gemini) no cuentan el razonamiento en completion_tokens pero sí en
        # total_tokens: se cobra lo que facturan.
        return prompt, max(completion, total - prompt)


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
