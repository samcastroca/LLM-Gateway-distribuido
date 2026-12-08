"""Cuerpo de POST /v1/chat/completions: el subconjunto de OpenAI que acepta el gateway."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: Literal["system", "user", "assistant"]
    content: str  # solo texto: imágenes o partes múltiples → 400 invalid_request


class ChatCompletionRequest(BaseModel):
    # Los campos desconocidos se ignoran: el SDK de OpenAI envía extras.
    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[Message] = Field(min_length=1)
    max_completion_tokens: int | None = Field(None, gt=0)
    max_tokens: int | None = Field(None, gt=0)
    temperature: float | None = None
    top_p: float | None = None
    stop: str | list[str] | None = None
    # Se aceptan en el esquema para poder rechazarlos con el error del contrato.
    stream: bool | None = None
    n: int | None = None
    tools: Any = None
    tool_choice: Any = None
    functions: Any = None
    function_call: Any = None
