"""Caché de respuestas (#24, ADR 0005): la clave de una petición y la respuesta guardada.

La caché vive en la base (tabla response_cache), compartida por todas las instancias: el gateway
sigue sin estado. Solo se usa con CACHE_TTL_S > 0.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

# Proveedor con que se registra un acierto en request_logs: no se llamó a ningún proveedor real.
CACHE_PROVIDER = "cache"


@dataclass(frozen=True)
class CachedResponse:
    provider: str  # quien dio la respuesta original
    model: str
    content: str
    finish_reason: Literal["stop", "length"]
    prompt_tokens: int
    completion_tokens: int


def cache_key(
    team_id: UUID,
    model_alias: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    temperature: float | None,
    top_p: float | None,
    stop: str | list[str] | None,
    response_format: dict | None = None,
) -> str:
    """SHA-256 de todo lo que cambia la respuesta, incluido el formato de salida (#60). Incluye
    el equipo: un equipo nunca recibe una respuesta generada para otro."""
    canonical = json.dumps(
        {
            "team_id": str(team_id),
            "model": model_alias,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "top_p": top_p,
            "stop": stop,
            "response_format": response_format,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
