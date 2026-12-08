"""Rutas /v1 compatibles con la API de OpenAI (docs/contrato-api.md)."""

import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.aliases import ALIASES
from app.auth import require_team
from app.config import Settings, get_settings
from app.errors import all_providers_failed, invalid_request, model_not_found
from app.providers import ChatRequest, Provider, ProviderError
from app.schemas import ChatCompletionRequest

router = APIRouter(prefix="/v1")
STARTED_AT = int(time.time())  # `created` de /v1/models
UNSUPPORTED = ("tools", "tool_choice", "functions", "function_call")


def get_providers(request: Request) -> dict[str, Provider]:
    """Dependencia de FastAPI: los proveedores que creó el lifespan, por nombre."""
    return request.app.state.providers


def output_limit(body: ChatCompletionRequest, settings: Settings) -> int:
    """Límite efectivo de salida: max_completion_tokens → max_tokens → DEFAULT_MAX_TOKENS."""
    if body.max_completion_tokens is not None:
        field, value = "max_completion_tokens", body.max_completion_tokens
    elif body.max_tokens is not None:
        field, value = "max_tokens", body.max_tokens
    else:
        return settings.default_max_tokens
    if value > settings.max_tokens_limit:
        raise invalid_request(
            "max_tokens_too_large",
            f"El límite de salida ({value}) supera el máximo de {settings.max_tokens_limit}.",
            field,
        )
    return value


def validate_supported(body: ChatCompletionRequest) -> None:
    if body.stream:
        raise invalid_request(
            "stream_not_supported", "El gateway no soporta respuestas en streaming.", "stream"
        )
    if body.n is not None and body.n > 1:
        raise invalid_request("unsupported_parameter", "Solo se admite n = 1.", "n")
    for field in UNSUPPORTED:
        if getattr(body, field) is not None:
            raise invalid_request(
                "unsupported_parameter", f"El parámetro '{field}' no está soportado.", field
            )


@router.post("/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    team_id: Annotated[uuid.UUID, Depends(require_team)],
    settings: Annotated[Settings, Depends(get_settings)],
    providers: Annotated[dict[str, Provider], Depends(get_providers)],
) -> dict:
    validate_supported(body)
    max_tokens = output_limit(body, settings)
    if body.model not in ALIASES:
        raise model_not_found(body.model)
    provider_name, model = ALIASES[body.model]

    chat_request = ChatRequest(
        model=model,
        messages=[{"role": m.role, "content": m.content} for m in body.messages],
        max_tokens=max_tokens,  # siempre se envía: el costo real nunca supera lo reservado
        temperature=body.temperature,
        top_p=body.top_p,
        stop=body.stop,
    )
    try:
        result = await providers[provider_name].complete(chat_request)
    except ProviderError as exc:
        raise all_providers_failed() from exc

    return {
        "id": f"chatcmpl-{request.state.request_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": result.model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": result.content},
                "finish_reason": result.finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "total_tokens": result.prompt_tokens + result.completion_tokens,
        },
    }


@router.get("/models")
async def list_models(team_id: Annotated[uuid.UUID, Depends(require_team)]) -> dict:
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "created": STARTED_AT, "owned_by": "llm-gateway"}
            for alias in ALIASES
        ],
    }
