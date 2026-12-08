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
    gateway_instance: str = "gateway-local"
    # Límite de tokens de salida si el cliente no envía ninguno, y máximo aceptado (contrato)
    default_max_tokens: int = Field(512, gt=0)
    max_tokens_limit: int = Field(4096, gt=0)
    # Tokens de plantilla por mensaje sumados a la estimación de entrada (regla de costo)
    message_overhead_tokens: int = Field(16, ge=0)
    # Proveedor simulado (pruebas de carga)
    mock_latency_ms: int = Field(200, ge=0)
    mock_error_rate: float = Field(0.0, ge=0, le=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
