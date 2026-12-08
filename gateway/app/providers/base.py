"""Interfaz común de los proveedores: mock, Ollama y Gemini la implementan (#6, #16)."""

from dataclasses import dataclass
from typing import Literal, Protocol


@dataclass(frozen=True)
class ChatRequest:
    """Petición ya validada que el gateway envía a un proveedor concreto."""

    model: str  # modelo real del proveedor, no el alias del cliente
    messages: list[dict[str, str]]  # [{"role": ..., "content": ...}]
    max_tokens: int  # límite efectivo de salida: siempre se envía (regla de costo del contrato)
    temperature: float | None = None
    top_p: float | None = None
    stop: str | list[str] | None = None
    # Salida en JSON (#60): json_object o json_schema, en la forma de OpenAI. None: texto libre.
    response_format: dict | None = None


@dataclass(frozen=True)
class ChatResult:
    content: str
    prompt_tokens: int
    completion_tokens: int
    finish_reason: Literal["stop", "length"]
    model: str


class ProviderError(Exception):
    """Fallo de un proveedor; la cadena de conmutación pasa al siguiente."""

    def __init__(self, provider: str, message: str):
        super().__init__(f"{provider}: {message}")
        self.provider = provider


class Provider(Protocol):
    name: str

    async def complete(self, request: ChatRequest) -> ChatResult: ...
