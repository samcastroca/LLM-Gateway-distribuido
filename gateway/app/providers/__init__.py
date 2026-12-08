"""Proveedores de LLM detrás de una interfaz común (ver base.py)."""

from app.providers.base import ChatRequest, ChatResult, Provider, ProviderError
from app.providers.mock import MockProvider
from app.providers.openai_compat import OpenAICompatibleProvider

__all__ = [
    "ChatRequest",
    "ChatResult",
    "MockProvider",
    "OpenAICompatibleProvider",
    "Provider",
    "ProviderError",
]
