"""Rutas /v1 compatibles con la API de OpenAI (docs/contrato-api.md)."""

import json
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from app.aliases import ALIASES
from app.auth import require_team
from app.billing import actual_cost, estimate_cost, max_price
from app.cache import CACHE_PROVIDER, CachedResponse, cache_key
from app.config import Settings, get_settings
from app.errors import all_providers_failed, budget_exceeded, invalid_request, model_not_found
from app.ledger import Ledger, Reservation, get_ledger
from app.providers import ChatRequest, ChatResult, Provider, ProviderError
from app.schemas import ChatCompletionRequest, ToolChoiceFunction

router = APIRouter(prefix="/v1")
STARTED_AT = int(time.time())  # `created` de /v1/models
UNSUPPORTED = ("functions", "function_call")  # la forma antigua de las herramientas


def get_providers(request: Request) -> dict[str, Provider]:
    """Dependencia de FastAPI: los proveedores que creó el lifespan, por nombre."""
    return request.app.state.providers


def elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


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


def cached_result(cached: CachedResponse) -> ChatResult:
    return ChatResult(
        content=cached.content,
        prompt_tokens=cached.prompt_tokens,
        completion_tokens=cached.completion_tokens,
        finish_reason=cached.finish_reason,
        model=cached.model,
    )


def payload_response(result: ChatResult) -> str:
    """Lo que se guarda en request_payloads.response: el texto, o con herramientas (#62) el JSON
    de las llamadas y el texto que las acompañe."""
    if not result.tool_calls:
        return result.content
    return json.dumps(
        {"content": result.content or None, "tool_calls": result.tool_calls}, ensure_ascii=False
    )


def response_message(result: ChatResult) -> dict:
    if not result.tool_calls:
        return {"role": "assistant", "content": result.content}
    # Como OpenAI: content null si el modelo solo pidió herramientas.
    return {
        "role": "assistant",
        "content": result.content or None,
        "tool_calls": result.tool_calls,
    }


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
    if isinstance(body.tool_choice, ToolChoiceFunction):
        nombres = {t.function.name for t in body.tools or []}
        if body.tool_choice.function.name not in nombres:
            raise invalid_request(
                "invalid_request",
                "tool_choice nombra una función que no está en tools.",
                "tool_choice",
            )


@router.post("/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    response: Response,
    team_id: Annotated[uuid.UUID, Depends(require_team)],
    settings: Annotated[Settings, Depends(get_settings)],
    providers: Annotated[dict[str, Provider], Depends(get_providers)],
    ledger: Annotated[Ledger, Depends(get_ledger)],
) -> dict:
    started = time.monotonic()
    validate_supported(body)
    max_tokens = output_limit(body, settings)
    if body.model not in ALIASES:
        raise model_not_found(body.model)
    chain = ALIASES[body.model]
    messages = [m.to_provider() for m in body.messages]
    tools = body.tools_for_provider()

    # Caché (#24, ADR 0005), solo con CACHE_TTL_S > 0. Un acierto pasa igual por la reserva y el
    # cierre (queda registrado, y un equipo sin saldo recibe 429), pero cobra 0.
    key = cached = None
    # Las peticiones con herramientas no se cachean (#62): la caché no guarda llamadas.
    if settings.cache_ttl_s > 0 and not tools:
        key = cache_key(
            team_id,
            body.model,
            messages,
            max_tokens,
            body.temperature,
            body.top_p,
            body.stop,
            response_format=body.output_format(),
        )
        cached = await ledger.cache_lookup(key)
        response.headers["X-Gateway-Cache"] = "hit" if cached else "miss"

    # Paso 2: reserva atómica. Los precios de la cadena se leen una vez: la estimación usa el
    # máximo (no se sabe qué eslabón responderá) y el cobro, el de quien respondió.
    prices = [await ledger.price(provider, model) for provider, model in chain]
    reservation = Reservation(
        request_id=uuid.UUID(request.state.request_id),
        team_id=team_id,
        period=datetime.now(UTC).date().replace(day=1),  # una vez por petición (contrato)
        model_alias=body.model,
        estimated_cost=estimate_cost(
            messages,
            max_tokens,
            max_price(prices),
            settings.message_overhead_tokens,
            tools,
            settings.tools_overhead_tokens,
        ),
    )
    if not await ledger.reserve(reservation, latency_ms=elapsed_ms(started)):
        raise budget_exceeded()

    # Paso 3: la cadena de proveedores (sin base de datos). Un fallo pasa al siguiente eslabón.
    # Con un acierto de caché no se llama a ninguno.
    failures: list[str] = []
    if cached:
        provider_name, result = CACHE_PROVIDER, cached_result(cached)
    else:
        for provider_name, model in chain:
            chat_request = ChatRequest(
                model=model,
                messages=messages,
                max_tokens=max_tokens,  # siempre se envía: el costo real nunca supera lo reservado
                temperature=body.temperature,
                top_p=body.top_p,
                stop=body.stop,
                response_format=body.output_format(),
                tools=tools,
                tool_choice=body.tool_choice_for_provider(),
                parallel_tool_calls=body.parallel_tool_calls,
            )
            try:
                result = await providers[provider_name].complete(chat_request)
                break
            except ProviderError as exc:
                failures.append(str(exc))
        else:
            # Paso 4b: liberación, con el resumen de cada fallo.
            await ledger.release(
                reservation,
                attempts=len(failures),
                latency_ms=elapsed_ms(started),
                error="; ".join(failures),
            )
            raise all_providers_failed()

    # Paso 4a: cierre en una transacción. Si la base falla aquí: 503 y la reserva queda retenida.
    await ledger.settle(
        reservation,
        provider=provider_name,
        model=result.model,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        # El eslabón que respondió es el siguiente a los que fallaron: se cobra con su precio.
        # Un acierto de caché no cobra: no hubo gasto en ningún proveedor.
        cost=Decimal(0)
        if cached
        else actual_cost(result.prompt_tokens, result.completion_tokens, prices[len(failures)]),
        attempts=0 if cached else len(failures) + 1,
        latency_ms=elapsed_ms(started),
        messages=messages,
        response=payload_response(result),
    )
    if key and not cached:
        stored = CachedResponse(
            provider_name,
            result.model,
            result.content,
            result.finish_reason,
            result.prompt_tokens,
            result.completion_tokens,
        )
        await ledger.cache_store(key, body.model, stored, settings.cache_ttl_s)

    return {
        "id": f"chatcmpl-{request.state.request_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": result.model,
        "choices": [
            {
                "index": 0,
                "message": response_message(result),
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
