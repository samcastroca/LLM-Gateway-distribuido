"""Cuerpo de POST /v1/chat/completions: el subconjunto de OpenAI que acepta el gateway."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: Literal["system", "user", "assistant"]
    content: str  # solo texto: imágenes o partes múltiples → 400 invalid_request


class TextFormat(BaseModel):
    type: Literal["text"]


class JsonObjectFormat(BaseModel):
    type: Literal["json_object"]


class JsonSchemaSpec(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    name: str = Field(min_length=1)
    json_schema: dict[str, Any] = Field(alias="schema")  # «schema» choca con BaseModel.schema
    description: str | None = None
    strict: bool | None = None


class JsonSchemaFormat(BaseModel):
    type: Literal["json_schema"]
    json_schema: JsonSchemaSpec


# Salida en JSON (#60): las tres formas de OpenAI; cualquier otra → 400 con param response_format.
ResponseFormat = Annotated[
    TextFormat | JsonObjectFormat | JsonSchemaFormat, Field(discriminator="type")
]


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
    response_format: ResponseFormat | None = None
    # Se aceptan en el esquema para poder rechazarlos con el error del contrato.
    stream: bool | None = None
    n: int | None = None
    tools: Any = None
    tool_choice: Any = None
    functions: Any = None
    function_call: Any = None

    def output_format(self) -> dict[str, Any] | None:
        """response_format tal como se reenvía al proveedor; «text» es el valor por defecto y no
        se envía."""
        if self.response_format is None or self.response_format.type == "text":
            return None
        return self.response_format.model_dump(by_alias=True, exclude_none=True)
