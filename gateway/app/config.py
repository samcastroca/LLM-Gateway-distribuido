"""Configuración del gateway, leída de variables de entorno (ver .env.example)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    db_host: str = "haproxy"
    db_port: int = 5433
    db_name: str = "yugabyte"
    db_user: str = "yugabyte"
    db_password: str  # obligatoria: solo llega por entorno, nunca escrita en el código
    # Segundos máximos para obtener una conexión y responder SELECT 1; con la base caída,
    # /health responde 503 en este tiempo en lugar de quedarse colgado.
    db_connect_timeout: float = 2.0
    # Plazo total de reintentos de cada paso ante fallos de la base. Al apagar un nodo las
    # escrituras se detienen de 11 a ~30 s, más lo que tarda en fallar una sentencia colgada
    # (db_statement_timeout_ms): 60 s deja margen sobre el peor caso medido (#49).
    db_retry_deadline: float = Field(60.0, gt=0)
    # Tiempo máximo de cada sentencia; si vence (57014) se reintenta dentro del plazo.
    db_statement_timeout_ms: int = Field(10_000, gt=0)
    gateway_instance: str = "gateway-local"
    # Límite de tokens de salida si el cliente no envía ninguno, y máximo aceptado (contrato)
    default_max_tokens: int = Field(512, gt=0)
    max_tokens_limit: int = Field(4096, gt=0)
    # Tokens de plantilla por mensaje sumados a la estimación de entrada (regla de costo)
    message_overhead_tokens: int = Field(16, ge=0)
    # Tokens de la plantilla con que el proveedor presenta las herramientas (#62), sumados a la
    # estimación cuando la petición trae tools. Medido en Ollama: ~85 (docs/contrato-api.md).
    tools_overhead_tokens: int = Field(256, ge=0)
    # Ollama local y Gemini (Google AI Studio), ambos con su API compatible con OpenAI
    ollama_base_url: str = "http://host.docker.internal:11434/v1"
    ollama_timeout_s: float = Field(60.0, gt=0)  # modelo en CPU: la primera carga es lenta
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini_api_key: str = ""  # vacía: el eslabón de Gemini falla y la cadena sigue
    gemini_timeout_s: float = Field(30.0, gt=0)
    # Caché de respuestas (#24, ADR 0005): segundos que vale una respuesta guardada; 0 la apaga.
    cache_ttl_s: int = Field(0, ge=0)
    # Proveedor simulado (pruebas de carga)
    mock_latency_ms: int = Field(200, ge=0)
    mock_error_rate: float = Field(0.0, ge=0, le=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
