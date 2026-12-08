"""Cuerpo de POST /v1/chat/completions: el subconjunto de OpenAI que acepta el gateway."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class FunctionCall(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1)
    arguments: str  # JSON en texto, como en OpenAI


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    type: Literal["function"] = "function"
    function: FunctionCall
    # Datos del proveedor que hay que devolver tal cual en el turno siguiente; Gemini 3+ pone
    # aquí la firma de su razonamiento (extra_content.google.thought_signature).
    extra_content: dict[str, Any] | None = None


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore")

    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = None  # solo texto: imágenes o partes múltiples → 400 invalid_request
    tool_calls: list[ToolCall] | None = None  # #62: el asistente pidió herramientas
    tool_call_id: str | None = None  # #62: a qué llamada responde un mensaje «tool»

    @model_validator(mode="after")
    def coherente(self) -> "Message":
        if self.role == "tool" and not self.tool_call_id:
            raise ValueError("un mensaje 'tool' necesita tool_call_id")
        if self.role != "tool" and self.tool_call_id is not None:
            raise ValueError("tool_call_id solo va en mensajes 'tool'")
        if self.role != "assistant" and self.tool_calls is not None:
            raise ValueError("tool_calls solo va en mensajes 'assistant'")
        if self.content is None and not self.tool_calls:
            raise ValueError("el mensaje necesita content")
        return self

    def to_provider(self) -> dict[str, Any]:
        """El mensaje como se reenvía y se registra: sin los campos ausentes."""
        return self.model_dump(exclude_none=True)


class FunctionSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    description: str | None = None
    parameters: dict[str, Any] | None = None
    strict: bool | None = None


class Tool(BaseModel):
    type: Literal["function"]
    function: FunctionSpec


class NamedFunction(BaseModel):
    name: str = Field(min_length=1)


class ToolChoiceFunction(BaseModel):
    type: Literal["function"]
    function: NamedFunction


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
    # Herramientas (#62). functions y function_call (la forma antigua) siguen rechazadas.
    tools: list[Tool] | None = Field(None, min_length=1)
    tool_choice: Literal["none", "auto", "required"] | ToolChoiceFunction | None = None
    parallel_tool_calls: bool | None = None
    functions: Any = None
    function_call: Any = None

    def tools_for_provider(self) -> list[dict[str, Any]] | None:
        return [t.model_dump(exclude_none=True) for t in self.tools] if self.tools else None

    def tool_choice_for_provider(self) -> str | dict[str, Any] | None:
        if isinstance(self.tool_choice, ToolChoiceFunction):
            return self.tool_choice.model_dump()
        return self.tool_choice

    def output_format(self) -> dict[str, Any] | None:
        """response_format tal como se reenvía al proveedor; «text» es el valor por defecto y no
        se envía."""
        if self.response_format is None or self.response_format.type == "text":
            return None
        return self.response_format.model_dump(by_alias=True, exclude_none=True)
