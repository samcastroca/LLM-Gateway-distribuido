"""Interfaz común de los proveedores: mock, Ollama y Gemini la implementan (#6, #16)."""

from dataclasses import dataclass
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class ChatRequest:
    """Petición ya validada que el gateway envía a un proveedor concreto."""

    model: str  # modelo real del proveedor, no el alias del cliente
    # [{"role", "content"}], y con herramientas (#62) también "tool_calls" o "tool_call_id"
    messages: list[dict[str, Any]]
    max_tokens: int  # límite efectivo de salida: siempre se envía (regla de costo del contrato)
    temperature: float | None = None
    top_p: float | None = None
    stop: str | list[str] | None = None
    # Salida en JSON (#60): json_object o json_schema, en la forma de OpenAI. None: texto libre.
    response_format: dict | None = None
    # Herramientas (#62), en la forma de OpenAI. None: sin herramientas.
    tools: list[dict] | None = None
    tool_choice: str | dict | None = None
    parallel_tool_calls: bool | None = None


@dataclass(frozen=True)
class ChatResult:
    content: str  # vacío cuando el modelo solo pidió herramientas
    prompt_tokens: int
    completion_tokens: int
    finish_reason: Literal["stop", "length", "tool_calls"]
    model: str
    # Llamadas a herramientas (#62): [{"id", "type": "function", "function": {"name", "arguments"}}]
    tool_calls: list[dict] | None = None


class ProviderError(Exception):
    """Fallo de un proveedor; la cadena de conmutación pasa al siguiente."""

    def __init__(self, provider: str, message: str):
        super().__init__(f"{provider}: {message}")
        self.provider = provider


class Provider(Protocol):
    name: str

    async def complete(self, request: ChatRequest) -> ChatResult: ...
